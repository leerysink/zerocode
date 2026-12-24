"""业务错误的唯一出口：service 层抛 BizError(status, message)，HTTP 形状由 main.py 统一翻译。

为什么要一层自定义错误：service 不该知道 HTTP，路由也不该到处写 try/except——
抛出点只说「业务上错在哪」，翻译成状态码与响应体这件事全局做一次。
新接口漏写处理时默认仍落到同一个形状，而不是 500 裸堆栈或静默返回空列表。
"""


class BizError(Exception):
    """业务规则不满足。status 用 HTTP 语义（400 入参不合法 / 404 不存在 / 403 越权）。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message
