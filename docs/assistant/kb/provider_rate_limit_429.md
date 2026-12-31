# 渠道限流、额度与余额 / Rate limit and quota

## 返回 HTTP 429、额度不足、余额不足怎么办？

先核对具体渠道和模型，以及服务商给出的错误说明。短期限流适合等待后再试，额度或余额问题需要在服务商侧处理。多条任务同时限流时，可由管理员降低并发，或选择已配置且支持所需能力的其他渠道。不要高频重提同一条可能已受理的请求。

## How do I handle 429, rate limits or insufficient quota?

Check the specific model, channel, and provider explanation. Temporary limits may clear after waiting, whereas exhausted quota or balance needs provider-side attention. Administrators can reduce concurrency or choose a compatible configured channel. Avoid repeated submissions of a request that may already have been accepted.
