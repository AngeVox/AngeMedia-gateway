# 渠道认证 401 / 403 / Provider authentication

## 401、403、认证失败或模型没有权限怎么办？

检查该渠道是否启用、密钥是否已配置、账号状态和当前选择的模型。如果同一密钥能获取模型列表或使用旧模型，却不能生成新模型，可能是模型权限、账号地区、服务政策或余额问题，而不一定是密钥错误。连接测试只验证已配置的渠道及对应请求，不能确认所有模型可生成。先核对服务商账号，避免自动重提。

## What do 401, 403 or model access errors mean?

Check whether the channel is enabled, its key is configured, and the account can access the selected model. A key that lists models or works with an older model may lack generation permissions or be affected by account, regional, quota or policy restrictions. A connection test does not establish generation access. Verify with the provider before retrying.
