# 任务一直排队 / Jobs stuck in queue

## 为什么任务长时间卡在排队、没有开始生成？

查看任务详情中的投递状态、最近失败信息和尝试次数，再到“诊断”查看当前队列健康与活跃任务。如果尚未被执行进程接收，优先排查负责投递任务的服务和实际使用的队列后端。如果已经开始处理，则根据当前阶段检查服务商、查询进度或文件保存。不要通过删除任务记录或重复提交来解卡。

如果提示 `catalog_snapshot_unavailable`，说明原任务需要的目录版本无法读取或校验。请保留原任务，联系管理员恢复对应目录数据，系统核验后才能继续原阶段。切换当前目录不会改变这个任务用的版本。不要更换模型或重复提交。

## Why is a job stuck in the queued state?

Check the job's delivery state, recent delivery errors and attempt count, then inspect the active queue backend and health in Diagnostics. If no worker has accepted it, inspect the dispatcher and the selected backend. If processing already started, investigate its actual stage, such as provider submission, polling or result import. Do not clear database records or submit duplicates.

If the error is `catalog_snapshot_unavailable`, the required catalog version cannot be read or verified. Keep the existing job and ask your administrator to restore that version. The original stage can continue once the version is verified. Switching the active catalog does not change which version this job needs. Do not switch models or submit a duplicate.
