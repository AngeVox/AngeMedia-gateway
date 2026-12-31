# ModelScope 异步图片进度 / ModelScope asynchronous image jobs

## ModelScope 图片一直 RUNNING、迟迟没有完成怎么办？

先检查同一条任务的阶段和状态。已经受理的编号用于继续查询；查询限流或网络失败时按已有任务等待，下载失败则单独检查保存，不重新生成。查询或导入超时表示本地等待结束，不能仅据此声称服务方失败或退款。若更改了密钥、端点或代理，核对原配置与原账号。账号绑定、实名、魔粒余额和模型权限需在 ModelScope 侧确认，不能通过盲目提高并发解决。

## Why does a ModelScope image stay RUNNING?

Inspect the same task's stage and recorded status. An accepted job keeps its identifier for polling; a rate-limited poll or failed import should not cause another generation. Poll or import timeout means local waiting ended, not proven upstream failure or refund. Check the original account and channel if credentials, endpoint or proxy changed. Confirm ModelScope account binding, verification, credits and model permission separately.
