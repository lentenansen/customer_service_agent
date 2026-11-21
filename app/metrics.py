"""Prometheus 指标定义（进程内注册，由 /metrics 端点暴露）。

prometheus-client 的 CollectorRegistry 默认是全局单例，多 worker 场景下
每个进程各维护一份，由 Prometheus 服务器统一抓取后聚合，天然支持水平扩展。

本模块只做两件事：
1. 定义指标（Counter / Histogram）
2. 提供 record_* 函数供业务代码写入指标
展示与分析交给 Prometheus + Grafana，不在进程内做任何统计。
"""
from prometheus_client import Counter, Histogram

from app import config

# 请求量：按路径 + 状态码分标签
http_requests = Counter(
    "cs_http_requests_total",
    "HTTP 请求总数",
    ["path", "status"],
)

# 请求延迟：Histogram 自带分桶，PromQL 里用 histogram_quantile 算 p50/p95/p99
request_latency = Histogram(
    "cs_request_latency_seconds",
    "HTTP 请求延迟（秒）",
    ["path"],
    buckets=[0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10],
)

# LLM 调用与 token（成本由 token 用量在 Grafana 里换算）
llm_calls = Counter("cs_llm_calls_total", "LLM 调用次数")
llm_input_tokens = Counter("cs_llm_input_tokens_total", "LLM 输入 token 数")
llm_output_tokens = Counter("cs_llm_output_tokens_total", "LLM 输出 token 数")
# 精细成本：每次调用累加真实成本（元），调用少也能看到精确小数
llm_cost_yuan = Counter("cs_llm_cost_yuan_total", "LLM 累计成本（元）")

# 工具调用 / 转人工 / 限流：都带标签
tool_calls = Counter("cs_tool_calls_total", "工具调用次数", ["name"])
handoffs = Counter("cs_handoffs_total", "转人工次数", ["trigger"])
rate_limited = Counter("cs_rate_limited_total", "限流命中次数", ["scope"])


def record_request(path: str, status: int, duration_ms: float) -> None:
    http_requests.labels(path=path, status=str(status)).inc()
    request_latency.labels(path=path).observe(duration_ms / 1000)


def record_llm_call(input_tokens: int | None, output_tokens: int | None) -> None:
    llm_calls.inc()
    llm_input_tokens.inc(input_tokens or 0)
    llm_output_tokens.inc(output_tokens or 0)
    # 精细成本：按真实 token 数 × 单价累加（元），保留到小数点后多位
    cost = (
        (input_tokens or 0) / 1000 * config.LLM_PRICE_INPUT_PER_1K
        + (output_tokens or 0) / 1000 * config.LLM_PRICE_OUTPUT_PER_1K
    )
    llm_cost_yuan.inc(cost)


def record_tool(name: str) -> None:
    tool_calls.labels(name=name).inc()


def record_handoff(trigger: str) -> None:
    handoffs.labels(trigger=trigger).inc()


def record_rate_limit(scope: str) -> None:
    rate_limited.labels(scope=scope).inc()
