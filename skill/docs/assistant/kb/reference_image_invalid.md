# 参考图不符合要求 / Invalid reference images

## 上传参考图失败、图生图或图片编辑提示不支持怎么办？

在工作台生成或编辑图片时，请上传文件或从素材库选图。工作台不会下载外部图片链接。先检查模型是否支持这类编辑，再核对图片总数、格式、尺寸和用途（原图、蒙版或标注）。如果素材已删除或不可读，请重新上传或选择另一张。

直接调用图片生成 API 时，有些模型也接受公开图片链接。若渠道只接收公网 URL，而你使用的是本地素材，需要先配置参考图中转。

## What if a reference image or upload is rejected?

In Studio, upload a file or choose an image from your library. Studio does not fetch external image links. Check that your model supports the operation, then check the total image count, format, dimensions and role (original, mask or markup). If a saved image is missing or unreadable, upload it again or choose a different one.

The direct image generation API also accepts public image links for some models. If your provider requires a public URL for a local image, configure a reference relay first.

## 为什么参考照片被忽略，生成图片和原图不像？

先确认创作页仍选中了参考图，且实际选的型号和操作支持参考。文生图不会使用原图像素；图生图可引导主体、风格或构图；局部编辑需明确哪些地方保留、哪些地方改变。参考图不是精确复制的保证。如果只有某处不一致，先核对同一任务保存的输入和素材是否正确，再考虑用支持局部编辑的型号调整。不要因参考效果不理想就盲目重复提交。

## Why is my reference photo ignored or the generated image different?

Check that the reference remains selected in Studio and that the chosen operation and model actually support it. Text-to-image does not use the original image pixels. Image-to-image guides the subject, style or composition; an edit needs explicit instructions about what to retain and change. A reference is not a guarantee of an exact copy. Check the existing job's inputs and media before retrying. For a small difference, consider a compatible local edit rather than blindly resubmitting.
