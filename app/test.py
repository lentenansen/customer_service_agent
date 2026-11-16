# @app.post("/api/chat")
# async def chat(req: ChatRequest, request: Request):
#     user_message = req.message.strip()
#     if not user_message:
#         raise HTTPException(status_code=400, detail="消息不能为空")
#
#     # 1) 登录用户走 Redis；未登录回退到进程内存（评测脚本/匿名试用）
#     user_id = store.get_user_id_by_token(req.token) if req.token else None
#     if req.token and not user_id:
#         raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
#
#     # 限流：登录用户按用户 ID，匿名按 IP
#     _enforce_rate_limit(
#         user_id or f"ip:{_client_ip(request)}",
#         "chat",
#         config.RATE_LIMIT_CHAT_PER_MIN,
#     )
#
#     if user_id:
#         session_id = user_id
#         history = store.get_messages(user_id, limit=config.MEMORY_MAX_TURNS * 2)
#         attempts = store.get_attempts(user_id)
#     else:
#         session_id = req.session_id.strip() or "anonymous"
#         history = get_messages(session_id)
#         attempts = get_attempts(session_id)
#
#     initial_messages = _to_chat_messages(history)
#     initial_messages.append(HumanMessage(content=user_message))
#
#     logger.info("=== 收到消息 session=%s%s ===", session_id,
#                 f"   user_id: {user_id}" if user_id else "")
#     logger.info("用户发送: %s | 当前连续失败次数: %s", user_message, attempts)
#
#     # 流式输出
#     async def event_stream():
#         """SSE 生成器：逐 token 流出回答，最后补一条元数据尾巴。"""
#         start = time.perf_counter()
#         reply_parts = []       # 收集最终回答文字，用于写回历史
#         final_state = None     # 图跑完后的最终 state（等价原来的 output）
#         hinted = set()         # 已提示过的工具，避免重复提示
#
#         try:
#             # 双流：messages 拿逐 token，values 拿最终 state
#             async for mode, chunk in agent_graph.astream(
#                 {
#                     "messages": initial_messages,
#                     "trace": [],
#                     "session_id": session_id,
#                     "attempts": attempts,
#                     "user_id": user_id,
#                 },
#                 stream_mode=["messages", "values"],
#             ):
#                 if mode == "values":
#                     # 记录最新 state 快照，循环结束后就是最终 state
#                     final_state = chunk
#                     continue
#
#                 # ---- mode == "messages"：逐 token 处理 ----
#                 message, metadata = chunk
#
#                 # ① 过滤路由节点的结构化 JSON 思考
#                 node = metadata.get("langgraph_node", "") if isinstance(metadata, dict) else ""
#                 if node == "route":
#                     continue
#
#                 # ② 工具调用开始 → 发"正在查询"提示
#                 tool_calls = getattr(message, "tool_calls", None)
#                 if tool_calls:
#                     for tc in tool_calls:
#                         name = tc.get("name", "") if isinstance(tc, dict) else ""
#                         if name and name not in hinted:
#                             hinted.add(name)
#                             hint = TOOL_HINT.get(name, f"正在执行 {name}")
#                             yield _sse({"type": "tool", "content": hint})
#
#                 # ③ 最终回答文字 → 逐片流出
#                 content = getattr(message, "content", "")
#                 if isinstance(content, str) and content:
#                     reply_parts.append(content)
#                     yield _sse({"type": "token", "content": content})
#
#         except Exception as exc:
#             logger.exception("LangGraph 流式运行失败")
#             yield _sse({"type": "error", "content": f"服务暂时不可用：{exc}"})
#             return
#
#         elapsed = time.perf_counter() - start
#
#         # ---- 收尾：等价原来 ainvoke 之后的所有逻辑 ----
#         if final_state is None:
#             yield _sse({"type": "error", "content": "服务暂时不可用"})
#             return
#
#         final_message = final_state["messages"][-1]
#         reply = "".join(reply_parts) or getattr(final_message, "content", "")
#         prompt_tokens, completion_tokens = _read_token_usage(final_message)
#         metrics.record_llm_call(prompt_tokens, completion_tokens)
#
#         logger.info(">>> 图节点轨迹: %s", " -> ".join(final_state.get("trace", [])))
#         logger.info("总耗时: %.2fs | 输入tokens: %s | 输出tokens: %s",
#                     elapsed, prompt_tokens, completion_tokens)
#         logger.info("助手: %s", reply)
#
#         # 写回会话历史（登录用户进 Redis，匿名进内存）
#         if user_id:
#             store.add_message(user_id, "user", user_message)
#             store.add_message(user_id, "assistant", reply)
#         else:
#             add_message(session_id, "user", user_message)
#             add_message(session_id, "assistant", reply)
#
#         # 更新连续失败计数
#         intent = final_state.get("intent", "")
#         is_clarify_turn = intent == "clarify" and not final_state.get("handoff_ticket_id")
#         if user_id:
#             if is_clarify_turn:
#                 attempts = store.increment_attempts(user_id)
#                 logger.info("连续失败次数更新为: %s", attempts)
#             else:
#                 store.reset_attempts(user_id)
#         else:
#             if is_clarify_turn:
#                 attempts = increment_attempts(session_id)
#                 logger.info("连续失败次数更新为: %s", attempts)
#             else:
#                 reset_attempts(session_id)
#
#         # 工单摘要
#         needs_human = False
#         handoff_info = None
#         ticket_id = final_state.get("handoff_ticket_id")
#         if ticket_id:
#             ticket = store.get_handoff_ticket(ticket_id)
#             if ticket:
#                 needs_human = True
#                 handoff_info = {
#                     "ticket_id": ticket["ticket_id"],
#                     "trigger": ticket["trigger"],
#                     "reason": ticket["reason"],
#                 }
#                 logger.info(">>> 本次已转人工: %s (%s)", ticket_id, ticket["trigger"])
#
#         # 元数据尾巴
#         yield _sse({
#             "type": "done",
#             "session_id": session_id,
#             "needs_human": needs_human,
#             "handoff": handoff_info,
#         })
#
#     return StreamingResponse(event_stream(), media_type="text/event-stream")
