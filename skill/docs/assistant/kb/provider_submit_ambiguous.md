# 无法确认提交结果 / Uncertain submission

## 提交后没有任务编号、状态不明确怎么办？

没有明确返回任务编号或连接中断时，AngeMedia 可能无法确认服务商是否接受了生成请求；也不能仅凭本地没有作品就判断未扣费。先到渠道控制台核对任务和扣费记录。已经拿到编号则继续处理该任务。只有核实未受理或用户确认承担重新生成的费用后，才重新发起。

## What if a submit response has no task identifier?

A missing identifier or lost connection can leave acceptance uncertain. No local asset is not proof that the provider did not accept or charge for the request. Check the provider's task and billing records. If an identifier already exists, work with the same task. Start a new request only after checking acceptance or explicitly accepting the risk of a new charge.

## 硅基流动 Kolors 返回 HTTP 402：要重试吗？

先去硅基流动控制台查看该型号的余额、额度和权限，再核对这次请求的任务和账单。HTTP 402 是支付或额度相关提示；只凭状态码看不出这次是否已受理或扣费。结果未知时不要重新生成，也不要换模型补交。

## SiliconFlow Kolors returned HTTP 402. Should I retry?

Check the model's access, balance and credits in your SiliconFlow account. Look up the original request and billing record. A 402 is a payment or quota-related response; it does not tell you whether that request was accepted or charged. If the outcome is unknown, do not submit another job or switch models to try again.
