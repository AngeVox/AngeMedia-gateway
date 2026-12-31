# 任务或视频超时 / Job timeout

## 生成超时意味着失败吗？可以重试吗？

任务超时只表示在允许的窗口内未完成，不一定表示服务商失败。检查任务当前状态、处理阶段、服务商状态和错误提示；视频与异步图片可能需要比普通图片更久。已获得上游编号时应优先继续查询已有任务。若提交是否成功尚不明确，先在服务商后台核对，避免重复计费；不要仅凭超时自动重新生成。

## Does a generation timeout mean failure?

A timeout means the local waiting window ended, not that the provider necessarily failed. Check the job's recorded status, stage, upstream status and diagnostic hint. Video and asynchronous image tasks can take longer. If an external identifier exists, continue checking the same task. If acceptance is uncertain, verify the provider's records before making a new billable request.

## 如何查看某个时段的失败任务？

可以问小助手“过去 24 小时有多少任务失败？”它按本地记录的结束时间统计，列出的明细可能只是一页。没有结束时间的旧记录不算在这个数字里。“当天创建的任务”按创建时间算，两者不一定相同。要查某个自然日，请说明时区，例如“北京时间 12 月 25 日”。起点计入，终点不计入。

## How can I count failed jobs within a time period?

Ask the assistant, for example, “How many jobs failed in the last 24 hours?” Failure counts use the recorded completion time. The total covers all matching records even when details are paginated. Old records with no completion time are excluded. For created-job counts use the creation time instead. Include a time zone when asking about a calendar day; the starting instant is included, the ending instant excluded.
