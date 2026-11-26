"""FastAPI 入口：电商智能客服 Agent。

处理链路：
网页发消息 -> 根据登录令牌取会话历史（Redis）-> 交给 LangGraph 图
-> 路由节点判断意图 -> 派给对应专家节点（内部可调工具）
-> 产出最终回答 -> 写回会话历史 -> 返回给网页

用户体系：注册/登录后签发令牌，聊天记录与连续失败计数都存 Redis，
因此刷新页面、重启服务、多 worker 都不会丢历史。
未登录仍可用（历史存进程内存），便于评测脚本直接调用。
"""
import asyncio

from rich import print as rprint
import logging
import sys
import time
import json
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from app import config, metrics, store
from app.graph import agent_graph
from app.test_shop import router as test_shop_router
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from fastapi.responses import Response
from app.memory import (
    add_message,
    get_attempts,
    get_messages,
    increment_attempts,
    reset_attempts,
)

# 工具名 → 中文提示：流式时展示"正在执行某工具"
TOOL_HINT = {
    "query_order_by_no": "正在查询订单",
    "query_logistics_by_no": "正在查询物流",
    "query_after_sale_by_no": "正在查询售后进度",
    "search_service_knowledge": "正在检索知识库",
    "request_human_handoff": "正在为您转接人工客服",
}


def _sse(data: dict) -> str:
    """把一条事件打包成 SSE 格式（data: json + 空行）。"""
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


# Windows 控制台默认编码可能是 GBK，先切成 UTF-8，保证日志中文可读
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")

logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL, logging.INFO),
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("customer-service")
logger.info("人工审核退款阈值: ¥%s | Redis: %s:%s/%s",
            config.REFUND_THRESHOLD, config.REDIS_HOST, config.REDIS_PORT, config.REDIS_DB)

app = FastAPI(title="电商智能客服 Agent", version="0.4.0")

# 测试购买 / 修改物流：演示用的下单与物流流转接口（含 /shop 页面）
app.include_router(test_shop_router)


@app.middleware("http")
async def _metrics_middleware(request: Request, call_next):
    """统计每个 HTTP 请求的状态码与耗时，写入 Prometheus 指标。

    这是 http_requests（请求量）和 request_latency（延迟）两个指标的唯一采集点，
    不能删。错误率不再单独计数，改由 PromQL 从 status=~"5.." 聚合。
    """
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        metrics.record_request(request.url.path, 500, (time.perf_counter() - started) * 1000)
        raise
    metrics.record_request(
        request.url.path, response.status_code, (time.perf_counter() - started) * 1000
    )
    return response


# ---------------- 请求/响应模型 ----------------

class AuthRequest(BaseModel):
    """注册与登录共用：用户名 + 密码。"""

    username: str = Field(..., min_length=2, max_length=32)
    password: str = Field(..., min_length=6, max_length=64)


class AuthResponse(BaseModel):
    token: str
    user_id: str
    username: str


class ChatRequest(BaseModel):
    """聊天请求：登录用户带 token；未登录可只带 session_id。"""

    message: str = Field(..., min_length=1, max_length=2000)
    session_id: str = Field(default="", max_length=64)
    token: str = Field(default="", max_length=128)


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    needs_human: bool = False
    handoff: dict | None = None


# ---------------- 页面与静态资源 ----------------

@app.get("/")
async def index():
    """首页：返回聊天网页。"""
    return FileResponse(config.BASE_DIR / "static" / "index.html")


app.mount(
    "/static",
    StaticFiles(directory=config.BASE_DIR / "static"),
    name="static",
)


@app.get("/human")
async def human_page():
    """人工客服工作台页面。"""
    return FileResponse(config.BASE_DIR / "static" / "human.html")


@app.get("/health")
async def health():
    """健康检查：附带 Redis 连通性。"""
    return {"status": "ok", "redis": store.ping()}


# @app.get("/dashboard")
# async def dashboard_page():
#     """监控看板页面。"""
#     return FileResponse(config.BASE_DIR / "static" / "dashboard.html")


def _mysql_ok() -> bool:
    """轻量探活：执行一次 SELECT 1。"""
    try:
        from sqlalchemy import text

        from app.db import engine

        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@app.get("/metrics")
async def metrics_endpoint():
    """Prometheus 抓取端点，返回标准文本格式。"""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# @app.get("/api/metrics")
# async def api_metrics():
#     """监控看板数据接口：运行指标 + 配置 + 依赖健康。"""
#     return {
#         "metrics": metrics.snapshot(),
#         "deps": {
#             "redis": store.ping(),
#             "mysql": _mysql_ok(),
#             "milvus_collection": config.MILVUS_COLLECTION,
#         },
#         "config": {
#             "model": config.QWEN_CHAT_MODEL,
#             "refund_threshold": config.REFUND_THRESHOLD,
#             "rate_limit_chat_per_min": config.RATE_LIMIT_CHAT_PER_MIN,
#             "rate_limit_auth_per_min": config.RATE_LIMIT_AUTH_PER_MIN,
#             "login_max_failures": config.LOGIN_MAX_FAILURES,
#         },
#         "tickets": {
#             "total": len(store.list_handoff_tickets(500)),
#         },
#     }


@app.get("/api/handoffs")
async def handoffs():
    """人工工作台接口：返回全部工单（最新在前）。"""
    return {"tickets": store.list_handoff_tickets()}


# ---------------- 限流与登录安全 ----------------

def _client_ip(request: Request) -> str:
    """取客户端 IP。

    注意：如果服务部署在 Nginx 等反向代理后面，需要改成读
    X-Forwarded-For 的第一段，并只信任可信代理写入的值。
    """
    return request.client.host if request.client else "unknown"


def _enforce_rate_limit(identity: str, scope: str, limit: int, window: int = 60) -> None:
    """固定窗口限流：超过限制抛 429，前端提示稍后再试。"""
    count = store.incr_window(f"{scope}:{identity}", window)
    if count > limit:
        metrics.record_rate_limit(scope)
        logger.warning("触发限流: scope=%s identity=%s count=%s", scope, identity, count)
        raise HTTPException(
            status_code=429,
            detail=f"请求过于频繁，请稍后再试（{scope} 每分钟最多 {limit} 次）",
        )


# ---------------- 用户体系 ----------------

@app.post("/api/register", response_model=AuthResponse)
async def register(req: AuthRequest, request: Request):
    """注册并直接登录。用户名重复返回 409。"""
    _enforce_rate_limit(_client_ip(request), "auth", config.RATE_LIMIT_AUTH_PER_MIN)
    user = store.register_user(req.username, req.password)
    if user is None:
        raise HTTPException(status_code=409, detail="用户名已存在")
    token = store.create_token(user["user_id"])
    logger.info("新用户注册: %s (%s)", user["username"], user["user_id"])
    return AuthResponse(token=token, **user)


@app.post("/api/login", response_model=AuthResponse)
async def login(req: AuthRequest, request: Request):
    """登录成功后签发令牌（有效期由 TOKEN_TTL 控制）。"""
    _enforce_rate_limit(_client_ip(request), "auth", config.RATE_LIMIT_AUTH_PER_MIN)

    # 连续失败锁定：达到上限后，即使密码正确也要等锁定窗口过期
    failures = store.get_login_failures(req.username)
    if failures >= config.LOGIN_MAX_FAILURES:
        raise HTTPException(
            status_code=429,
            detail=f"登录失败次数过多，请 {config.LOGIN_LOCK_SECONDS // 60} 分钟后再试",
        )

    user = store.verify_login(req.username, req.password)
    if user is None:
        count = store.record_login_failure(req.username, config.LOGIN_LOCK_SECONDS)
        logger.warning("登录失败: %s（累计 %s 次）", req.username, count)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    store.clear_login_failures(req.username)
    token = store.create_token(user["user_id"])
    logger.info("用户登录: %s (%s)", user["username"], user["user_id"])
    return AuthResponse(token=token, **user)


@app.post("/api/logout")
async def logout(token: str = ""):
    """退出登录：吊销令牌（聊天记录保留在 Redis）。"""
    store.revoke_token(token)
    return {"ok": True}


@app.get("/api/history")
async def history(token: str = "", limit: int = 50):
    """读取该用户的聊天记录，供页面刷新后回显。"""
    user_id = store.get_user_id_by_token(token)
    if not user_id:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    return {"user_id": user_id, "messages": store.get_messages(user_id, limit=limit)}


# ---------------- 聊天主流程 ----------------

def _to_chat_messages(history: list[dict[str, str]]):
    """把历史 dict 转成 LangChain 消息对象（只含 user/assistant）。"""
    messages = []
    for m in history:
        if m["role"] == "assistant":
            messages.append(AIMessage(content=m["content"]))
        else:
            messages.append(HumanMessage(content=m["content"]))
    return messages


def _read_token_usage(message: AIMessage) -> tuple:
    """兼容两种 token 用量返回格式（字典 / 对象）。"""
    usage = getattr(message, "usage_metadata", None)
    if isinstance(usage, dict):
        return usage.get("input_tokens"), usage.get("output_tokens")
    if usage is not None:
        return getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None)
    token_usage = getattr(message, "response_metadata", {}).get("token_usage", {})
    return token_usage.get("prompt_tokens"), token_usage.get("completion_tokens")

class _ClientDisconnected(Exception):
    """客户端中途断开的内部标记（非业务异常，仅用于跳转到止损分支）。"""

@app.post("/api/chat")
async def chat(req: ChatRequest, request: Request):
    user_message = req.message.strip()
    if not user_message:
        raise HTTPException(status_code=400, detail="消息不能为空")

    # 1) 登录用户走 Redis；未登录回退到进程内存（评测脚本/匿名试用）
    user_id = store.get_user_id_by_token(req.token) if req.token else None
    if req.token and not user_id:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")

    # 限流：登录用户按用户 ID，匿名按 IP
    _enforce_rate_limit(
        user_id or f"ip:{_client_ip(request)}",
        "chat",
        config.RATE_LIMIT_CHAT_PER_MIN,
    )

    if user_id:
        session_id = user_id
        history = store.get_messages(user_id, limit=config.MEMORY_MAX_TURNS * 2)
        attempts = store.get_attempts(user_id)
    else:
        session_id = req.session_id.strip() or "anonymous"
        history = get_messages(session_id)
        attempts = get_attempts(session_id)

    initial_messages = _to_chat_messages(history)
    initial_messages.append(HumanMessage(content=user_message))

    logger.info("=== 收到消息 session=%s%s ===", session_id, f"   user_id: {user_id}" if user_id else "")
    logger.info("用户发送: %s | 当前连续失败次数: %s", user_message, attempts)

    # 流式输出
    async def event_stream():
        """ SSE 生成器 逐 token 流出回答，最后补一条 元数据"""

        start = time.perf_counter()
        reply_parts = []  # 收集最终回答的文字，用于写回历史
        final_state = None  # 图跑完后的最终状态，取 intent/trace/工单
        hinted = set()  # 已经提示过的工具，避免重复提示
        token_chunks = 0  # 流出的文字片段数（统计用）
        tool_hint_count = 0  # 发出的工具提示数（统计用）
        usage_input = 0  # 从 chunk 累积的输入 token（流式下 usage 在 chunk 上）
        usage_output = 0  # 从 chunk 累积的输出 token

        logger.info(">>> 开始流式输出 session=%s | 历史%d条 | 连续失败=%s",
                    session_id, len(initial_messages), attempts)

        try:

            # 外层：整段流式总超时。超时则取消 astream，返回已生成的部分，
            # 防止多轮工具调用 + 子 Agent 串联把请求无限拖长、持续烧 token。
            async with asyncio.timeout(config.STREAM_TIMEOUT_SECONDS):
                # subgraphs=True：让子 Agent 内部（model/tools 节点）的 token
                # 也穿透到外层，这样"正在查询订单"提示和逐字回答才能拿到。
                # 此时事件是 (namespace, mode, data) 三元组，data = (message, metadata)
                async for namespace, mode, data in agent_graph.astream(
                        {
                            "messages": initial_messages,
                            "trace": [],
                            "session_id": session_id,
                            "attempts": attempts,
                            "user_id": user_id,
                        },
                        stream_mode=["messages", "values"],
                        subgraphs=True,
                ):
                    # 客户端断开探测：每个事件产出前探测一次
                    if config.STREAM_DISCONNECT_CHECK and await request.is_disconnected():
                        logger.warning(">>> 客户端已断开，中止流式 session=%s", session_id)
                        raise _ClientDisconnected
                    if mode == "values":
                        # 记录最新 state 快照，循环结束后就是最终状态。
                        # 注意：subgraphs 下 values 也可能带 namespace，这里只看顶层
                        if namespace == ():
                            final_state = data
                        continue

                    # mode == "messages"：data = (message, metadata)
                    message, metadata = data
                    node = metadata.get("langgraph_node", "") if isinstance(metadata, dict) else ""

                    # 流式下 token 用量挂在 chunk 的 usage_metadata 上（最后一条 chunk 带完整 usage），
                    # 父图收尾的完整 AIMessage 不会回填 usage，所以在这里逐条累积。
                    # 注意：需配合 llm.py 里的 stream_usage=True，千问才会在流式下返回 usage。
                    um = getattr(message, "usage_metadata", None)
                    if um:
                        if isinstance(um, dict):
                            usage_input = um.get("input_tokens") or usage_input
                            usage_output = um.get("output_tokens") or usage_output
                        else:
                            usage_input = getattr(um, "input_tokens", None) or usage_input
                            usage_output = getattr(um, "output_tokens", None) or usage_output

                    # ① 过滤路由节点的结构化 JSON（它不是给用户看的）
                    if node == "route":
                        continue

                    # ② 工具调用开始信号 → 发"正在查询…"提示
                    tool_calls = getattr(message, "tool_calls", None)
                    if tool_calls:
                        for tc in tool_calls:
                            name = tc.get("name", "") if isinstance(tc, dict) else ""
                            if name and name not in hinted:
                                hinted.add(name)
                                hint = TOOL_HINT.get(name, f"正在执行 {name}")
                                tool_hint_count += 1
                                logger.info(">>> 工具调用: %s → 提示「%s」", name, hint)
                                yield _sse({"type": "tool", "content": hint})

                    # 工具返回（ToolMessage）：不流出给用户，记一条 debug 日志便于追踪
                    if isinstance(message, ToolMessage):
                        logger.debug(">>> 工具返回: %s | %s",
                                     getattr(message, "name", ""),
                                     str(getattr(message, "content", ""))[:80])

                    # ③ 逐 token 流出文字。
                    #    只流 AIMessageChunk（逐字片段）；跳过 ToolMessage（工具返回）
                    #    和完整 AIMessage（父图节点收尾消息，避免和 token 重复）。
                    #    注意：必须用 type() 精确判断，因为 AIMessageChunk 是
                    #    AIMessage 的子类，isinstance 会把 chunk 也误判进去。
                    content = getattr(message, "content", "")
                    if isinstance(content, str) and content:
                        if type(message) is AIMessage or isinstance(message, ToolMessage):
                            continue
                        reply_parts.append(content)
                        token_chunks += 1
                        yield _sse({"type": "token", "content": content})
        except _ClientDisconnected:
            # 客户端已走，无需再 yield 任何东西（没人接收）。
            # 已产生的 token 成本由 finally 统一记录，不会漏。
            logger.info(">>> 因客户端断开提前结束 session=%s", session_id)
            return
        except TimeoutError:
            # 整段超时：保留已生成的部分，正常收尾，前端仍能显示到一半的内容。
            logger.warning(">>> 流式超时（>%ss），返回已生成部分 session=%s",
                           config.STREAM_TIMEOUT_SECONDS, session_id)
            # 注意：这里不 return，继续往下走到「补发 done 事件」的逻辑
        except Exception as exc:
            logger.exception("LangGraph 流运行失败")
            yield _sse({"type": "error", "content": f"服务暂不可用：{exc}"})
            return
        finally:
            # 记录token成本
            metrics.record_llm_call(usage_input, usage_output)

        elapsed = time.perf_counter() - start

        if final_state is None:
            yield _sse({"type": "error", "content": "服务暂不可用"})
            return

        final_message = final_state["messages"][-1]
        reply = "".join(reply_parts) or getattr(final_message, "content", "")

        # 兜底：转人工等"非流式节点"直接返回完整 AIMessage，前面没有 token 流出，
        # 这里补发一次，保证前端至少能显示最终话术。
        if not reply_parts and reply:
            logger.info(">>> 非流式节点兜底补发：一次性吐出完整话术")
            yield _sse({"type": "token", "content": reply})

        logger.info(">>> 图节点轨迹: %s", " -> ".join(final_state.get("trace", [])))
        logger.info(">>> 流式统计: 文字片段%s个 | 工具提示%s个 | 回复字数%s",
                    token_chunks, tool_hint_count, len(reply))
        logger.info("总耗时: %.2fs | 输入tokens: %s | 输出tokens: %s",
                    elapsed, usage_input, usage_output)
        logger.info("助手: %s", reply)

        # 3) 写回会话历史（登录用户进 Redis，匿名进内存）
        if user_id:
            store.add_message(user_id, "user", user_message)
            store.add_message(user_id, "assistant", reply)
        else:
            add_message(session_id, "user", user_message)
            add_message(session_id, "assistant", reply)

        # 4) 更新连续失败计数
        intent = final_state.get("intent", "")
        is_clarify_turn = intent == "clarify" and not final_state.get("handoff_ticket_id")
        if user_id:
            if is_clarify_turn:
                new_attempts = store.increment_attempts(user_id)
                logger.info("连续失败次数更新为: %s", new_attempts)
            else:
                store.reset_attempts(user_id)
        else:
            if is_clarify_turn:
                new_attempts = increment_attempts(session_id)
                logger.info("连续失败次数更新为: %s", new_attempts)
            else:
                reset_attempts(session_id)

        # 5) 工单摘要回传前端
        needs_human = False
        handoff_info = None
        ticket_id = final_state.get("handoff_ticket_id")
        if ticket_id:
            ticket = store.get_handoff_ticket(ticket_id)
            if ticket:
                needs_human = True
                handoff_info = {
                    "ticket_id": ticket["ticket_id"],
                    "trigger": ticket["trigger"],
                    "reason": ticket["reason"],
                }
                logger.info(">>> 本次已转人工: %s (%s)", ticket_id, ticket["trigger"])

        yield _sse({
            "type": "done",
            "session_id": session_id,
            "needs_human": needs_human,
            "handoff": handoff_info,
        })

    return StreamingResponse(event_stream(), media_type="text/event-stream")
