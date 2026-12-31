"""原生提案工具的公开参数；无用户名、Cookie、运行上下文或确认字段。"""
from pydantic import Field, JsonValue
from pydantic.json_schema import SkipJsonSchema

from ..schemas import ImageRequest
from .video_job_admission import QueuedVideoRequest
from ..layered_images import LayeredImageRequest
from .assistant_business_specs import BusinessToolSpec, StrictArgs


class ImageProposalArgs(StrictArgs):
    request: LayeredImageRequest | ImageRequest


class CatalogImageRequest(ImageRequest):
    # Legacy callers may still send this field. Admission rejects it explicitly rather
    # than dropping an attempted override; it is not part of a catalog tool's recipe.
    provider_model: SkipJsonSchema[str | None] = None


class CatalogImageProposalArgs(StrictArgs):
    request: LayeredImageRequest | CatalogImageRequest


class VideoProposalArgs(StrictArgs):
    request: QueuedVideoRequest


class ProposalRevisionArgs(StrictArgs):
    action_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    version: int = Field(ge=1)
    changes: dict[str, JsonValue] = Field(min_length=1, max_length=48)


class ProposalListArgs(StrictArgs):
    limit: int = Field(default=3, ge=1, le=5)


ACTION_TOOLS = (
    BusinessToolSpec('propose_image', ImageProposalArgs, '根据明确的出图需求创建图片提案，展示到确认卡；不会生成或收费。按当前目录型号和操作的实际请求结构填写字段。普通的无字、无人等画面排除条件写入 prompt；仅在用户明确要求且当前结构支持时填独立控制项。不要自行添加格式、水印或其它默认设置。明确要求的独立控制不能满足时说明并询问，不能偷偷删掉或更换型号。只引用用户已提供的网关图片；分清原图、标注图和辅助参考图，不自行编造路径。特殊输出和拆分图层须使用当前结构支持的专用请求。Only use fields advertised for the chosen model and operation. Express ordinary visual exclusions in prompt; do not claim a separate control was used. If an explicitly required control is unsupported, ask the user to choose. 只有用户明确要另一份才新建提案。', ('proposal_write',)),
    BusinessToolSpec('propose_video', VideoProposalArgs, '根据明确的视频需求创建视频提案，展示到确认卡；不会提交视频。传入符合型号协议的视频请求，不等待生成完成；远程引用可能变化。Wan 2.2 Fast 使用 provider=pollinations 和 model=alibaba/wan-2.2-fast。', ('proposal_write',)),
    BusinessToolSpec('revise_media_proposal', ProposalRevisionArgs, '修改本会话尚未确认提案。先读取media_action_list取得真实id和当前version，只传要改的请求字段；服务端保留其余完整内容。如需更换已核对型号，先请用户在本轮明确选择新型号；否则保留原路由。旧确认失效，仍需用户在卡片确认。重复调用若返回 superseded，表示旧修订已被替代，不能执行或确认；先调用 media_action_list 核对当前版本，不把旧修订当作新任务回执。', ('proposal_write',)),
    BusinessToolSpec('media_action_list', ProposalListArgs, '读取本会话最近提案、当前版本和真实任务引用；提示词仅摘要，修改时只传变化字段，不用摘要替换全文。', ('database_read',)),
)
