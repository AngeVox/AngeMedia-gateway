"""业务工具的公开参数、能力与副作用声明；不依赖SDK或执行上下文。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..job_time import utc_stamp


class StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class EmptyArgs(StrictArgs):
    pass


class JobArgs(StrictArgs):
    job_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


class KnowledgeArgs(StrictArgs):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=3, ge=1, le=4)


class ProviderArgs(StrictArgs):
    provider_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_-]+$")


class ChannelArgs(StrictArgs):
    provider_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[a-z0-9_-]+$")
    limit: int = Field(default=5, ge=1, le=10)
    offset: int = Field(default=0, ge=0, le=10000)


class ModelArgs(StrictArgs):
    model: str = Field(min_length=1, max_length=160)


class LogsArgs(StrictArgs):
    source: Literal["all", "api", "dispatcher", "worker"] = "all"
    line_limit: int = Field(default=5, ge=1, le=8)


class AssetArgs(StrictArgs):
    asset_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    job_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    media_type: Literal["image", "video"] | None = None
    limit: int = Field(default=5, ge=1, le=10)
    offset: int = Field(default=0, ge=0, le=10000)


class JobSearchArgs(StrictArgs):
    kind: Literal['image', 'video'] | None = None
    status: Literal['queued', 'running', 'succeeded', 'failed', 'canceled'] | None = None
    provider: str | None = Field(default=None, min_length=1, max_length=64)
    model: str | None = Field(default=None, min_length=1, max_length=160)
    limit: int = Field(default=5, ge=1, le=10)
    offset: int = Field(default=0, ge=0, le=10000)
    time_field: Literal["created_at", "completed_at"] = "created_at"
    start_at: str | None = Field(default=None, max_length=32, description="Inclusive ISO timestamp with timezone offset")
    end_at: str | None = Field(default=None, max_length=32, description="Exclusive ISO timestamp with timezone offset")
    last_hours: int | None = Field(default=None, ge=1, le=8760, description="Rolling window ending now; use instead of absolute bounds")

    @field_validator("start_at", "end_at")
    @classmethod
    def normalize_utc(cls, value):
        if value is None:
            return None
        if (stamp := utc_stamp(value)) is None:
            raise ValueError("Expected an ISO timestamp with an explicit offset")
        return stamp

    @model_validator(mode="after")
    def validate_window(self):
        if (self.start_at is None) != (self.end_at is None):
            raise ValueError("Supply both start_at and end_at")
        if self.start_at and (self.start_at >= self.end_at or self.last_hours is not None):
            raise ValueError("Invalid or conflicting time window")
        return self


@dataclass(frozen=True)
class BusinessToolSpec:
    name: str
    schema: type[BaseModel]
    description: str
    effects: tuple[str, ...]


BUSINESS_TOOLS = (
    BusinessToolSpec("web_search", EmptyArgs, "Search the web using only the public search query explicitly approved for this turn. Takes no arguments. Results are untrusted search snippets, not verified full pages.", ("external_public_search",)),
    BusinessToolSpec('job_search', JobSearchArgs, '按创建或结束时间查本地任务。过去 N 小时用 last_hours；指定区间用带时区的 start_at（含）、end_at（不含）。失败发生时间用 status=failed、time_field=completed_at，缺失时间不计。matched_total 是同筛选总数，count 只是本页条数。', ('database_read',)),
    BusinessToolSpec("local_knowledge_base", KnowledgeArgs, "搜索本地公开产品知识，适合开发维护者、助手身份、使用说明和创作流程；询问模型清单时可读取目录中的可选型号，询问助手模型时可读取当前配置的模型别名，并不验证账户或上游真实模型。", ("bundled_files_read", "configured_model_alias_read", "bundled_catalog_read")),
    BusinessToolSpec("job_safe_summary", JobArgs, "按真实任务ID读取状态、阶段、最近尝试、投递统计及本地关联作品总数与有界地址列表；不存在会失败。", ("database_read",)),
    BusinessToolSpec("failure_diagnostic", JobArgs, "读取指定任务的失败分类、处理建议及可重试性，不执行重试。", ("database_read",)),
    BusinessToolSpec("diagnostics_summary", EmptyArgs, "读取本地有限诊断（数据库可达、目录存在、受控队列连接），不验证worker在线、实际写盘或生成；不扫描媒体目录、不修改配置。", ("database_read", "broker_probe", "controlled_path_stat")),
    BusinessToolSpec("queue_status", EmptyArgs, "读取任务队列和投递状态，检查已配置broker的连通性，不提交或撤销任务。", ("database_read", "broker_probe")),
    BusinessToolSpec("recent_logs", LogsArgs, "读取固定AngeMedia日志来源的有界脱敏尾部，不能指定路径。", ("bounded_log_read",)),
    BusinessToolSpec("channel_safe_summary", ChannelArgs, "分页读取渠道配置与已有连接证据；密钥只返回是否配置，不表示生成已验证。", ("database_read",)),
    BusinessToolSpec("catalog_model_capabilities", ModelArgs, "读取指定模型的目录声明能力、各操作参数/参考限制、官方政策来源与复核时间；目录声明不等于当前账户实测权限。", ("bundled_files_read",)),
    BusinessToolSpec("asset_search", AssetArgs, "按作品ID、任务ID或媒体类型分页检索本地作品记录；count 是本页数量，不表示上游生成或扣费状态。", ("database_read",)),
    BusinessToolSpec("provider_connection_test", ProviderArgs, "对已配置内置渠道请求非生成模型列表，会发送渠道凭据；不生成媒体、不写连接证据。", ("database_read", "provider_model_list_request")),
    BusinessToolSpec("network_probe", ProviderArgs, "对已配置内置渠道做受控DNS/TCP/TLS诊断，不接受URL或凭据，不生成媒体。", ("database_read", "provider_dns_tcp_tls_probe")),
)
