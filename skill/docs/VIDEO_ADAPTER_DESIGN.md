# 视频渠道与任务

客户端向 `POST /v1/videos` 提交请求，使用返回的本地任务编号查询 `GET /v1/videos/{task_id}`。渠道的任务编号用于向原渠道查询进度；客户端无需自己拼接查询地址。

渠道受理、处理完成和作品可下载是三个时间点。渠道还没有提供有效视频地址时，继续查看原任务；下载失败时，先查看下载状态。提交结果未知时请核对渠道记录，避免重复生成或计费。

- 接入新渠道：[视频适配器接口](video_channels/ADAPTER_CONTRACT.md)
- 调用示例：[Agnes Video](AGNES_VIDEO_CALL_EXAMPLES.md)
- 型号与输入：[视频生成](SKILL_VIDEO_GENERATION.md)
