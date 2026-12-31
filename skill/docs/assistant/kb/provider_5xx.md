# 服务商 5xx、过载和队列满 / Provider 5xx and overload

## 服务商返回 500、502、503 或 504 怎么处理？

5xx 可能是临时故障、网关异常或服务过载，先检查渠道连接和任务阶段。如果故障发生在查询阶段，可继续查询同一任务；提交阶段连接中断或返回不明确的 5xx 时，不能确定服务商是否已经受理。Agnes 视频提交明确提示队列已满且没有任务编号时，表示本次未受理；其他 503 需核对具体响应与任务记录再决定是否重试。

## How should I handle provider 500, 502, 503 or 504?

A 5xx can indicate a temporary provider error, gateway issue or overload. Check the channel and job stage. Continue polling an existing task when a query fails; ambiguous errors during submission do not prove it was rejected. An explicit Agnes video queue-full rejection without an identifier means the request was not accepted; other 503 responses need individual evidence before retrying.
