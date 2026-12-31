# 视频分镜 / Planning a video shot

## 短视频分镜和运镜怎么写？为什么画面跳切或闪烁？

短片先写一个能在单镜头里看清的变化：起始画面 → 一个动作 → 结束状态，再选固定机位、跟拍或缓慢推进中的一种。例如：中景，陶艺师把杯子转半圈，停在刻花朝向镜头的位置；机位固定，窗光方向不变。动作挤在一起、视角互相矛盾或频繁换景时，先拆成分镜，再分别创作、后期剪接。把“节奏舒缓”写进描述；实际时长和尺寸要从所选视频型号的选项中选择。

## How do I storyboard a short video or reduce flicker and jump cuts?

For one shot, define a starting view, one readable action and an ending pose. Choose one camera move, or lock the camera. For example: a medium shot of a potter turning a cup half a turn until its carving faces the lens; the camera stays still and the window light stays on the left. If the prompt asks for multiple locations or conflicting camera moves, split it into shots and edit them together later. Choose an actual supported duration and size separately from the description.

## 怎样把照片做成视频？图生视频如何描述主体动作和镜头？

想让视频从这张照片开始，就把图作为首帧，而不只是风格参考；先确认所选操作接受首帧。提示词重点写照片之后发生什么、哪些不变。例如：猫在窗边眨一次眼，镜头慢慢推近，保持花纹、背景和光向不变，最后停在近景。参考图仅引导外观，不保证开头逐像素一致。没有可用图片时可以先写分镜，但不能说已绑定参考素材。

## How can I animate a still photo without changing the subject?

To start from the photo, choose an image-to-video operation that accepts a first frame. A style reference alone does not specify the opening frame. Describe what moves after that frame and what must stay put: “The cat blinks once. Push in slowly and hold on a close-up. Keep its markings, the window and the direction of light unchanged.” An input frame is not a pixel-accuracy guarantee. If the photo is missing, draft the shot first and attach it before generation.

## 首帧、尾帧、关键帧和参考图有什么区别？

首帧指定起点，尾帧指定终点；两张图若是一前一后的动作，应选支持相应关键帧的操作。普通参考图用于引导角色、风格或环境，不表示开始和结束。多张素材要逐一说明用途：哪张是起点、哪张是终点，还是只参考外形。先查所选型号支持的角色、组合和数量；不支持时，改分镜或另选型号，不要悄悄丢掉尾帧或把多图当单图。

## What is the difference between a keyframe, first frame, last frame and reference?

With two photos, use the first as the beginning and the second as the ending if those are their intended roles. A first frame sets the opening; a last frame sets the ending. Use a keyframe operation that accepts the endpoints you need. A reference guides appearance, style or environment rather than fixing the beginning or end. Label each input by role. Check allowed roles, combinations and limits for the selected model. If an end frame or multiple references are not supported, adjust the shot or choose a compatible option rather than silently dropping an input.
