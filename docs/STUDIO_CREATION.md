# Make your first image or video in Studio

[简体中文](STUDIO_CREATION_CN.md)

Open **Assistant** in Studio’s top bar if you want to talk through an idea before committing to it. If you have reference files ready and want to set the inputs yourself, start on **Generate Image** or **Generate Video**.

## Choose a Studio appearance

Open **Appearance** in the top bar to choose the Studio layout (Modern Studio or Classic Studio) separately from the light or dark color scheme. The modern layout has a collapsible grouped sidebar; the classic layout keeps the familiar horizontal navigation. Both use an expandable navigation menu on narrow screens. Switching layouts keeps your current input, tasks and selected model intact.

Your choices are saved in this browser. If you explicitly saved a light or dark preference before upgrading, the first visit uses the classic layout; new users and browsers without a saved preference start with the modern layout. You can switch at any time without signing in again. The modern sidebar remembers collapsed groups when you refresh or change the language in the same browser tab.

## First-time setup

1. Sign in to Studio. In **Providers**, enable an image or video provider you have access to and enter the credentials it requires. After listing models, check generation access and pricing in your provider account.
2. For conversational creation, open **Assistant → Settings**, turn on **Enable model assistant**, enter an OpenAI-compatible chat API address, a chat model that supports tool calls, and any key that endpoint requires. Save the settings. **Test Connection** checks the chat service, not image or video access. You don’t need a chat model to use the generation forms directly.
3. **Just discussing ideas?** Leave generation permission off. You can still review drafts. To submit from chat, an administrator must open **Assistant → Settings → Assistant generation permissions**, enable **Allow media generation that may incur charges**, and save. Agnes proposals also require **Allow Agnes media channels**. These permissions apply across the service; enabling them does not start generation. There is no per-account price quote, and chat may be billed separately. Never paste keys into chat.

<details>
<summary>For administrators: API and environment configuration</summary>

The [authenticated admin API](admin-session-context.md) also accepts `POST /v1/admin/config`. To allow potentially charged proposals for this installation, the request body is `{"settings":{"ANGE_ASSISTANT_ALLOW_PAID":"true"}}`. This does not confirm any individual proposal. If configuring through the environment, pass the variable to the running service; a Compose `.env` file alone does not pass through unmapped variables. The separate Agnes setting is `ANGE_ASSISTANT_ALLOW_AGNES`. Saved gateway settings take precedence.

</details>

## Turn an idea into an image

> Draft a poster for a coffee shop opening. Deep green background, one white cup in the bottom right. Leave room for me to add the headline in the top left. No lettering in the image. Show me the proposal first.

- **No model in mind?** Leave **Media model: Auto** to let the assistant choose from enabled models that fit the request. If you need a specific one, use the picker and check its provider and upstream model. It limits this turn’s media proposal; it neither changes the chat model nor starts generation. If the catalog changes, select the model again.
- **Editing a photo?** On **Generate Image**, choose a model and operation that support editing, then upload the photo or select it from the library. Say what to keep as well as what to change: “Keep the cup shape and its printed design. Change only the tabletop to pale wood.” The image form does not accept external image URLs. Typing a file path into chat does not upload it. A text-only image model cannot use a picture just because the prompt mentions it.
  To continue editing in chat, ask the Assistant to list the images linked to the original job, then specify which one to use. If you opened **View work** on the proposal card, the ID follows `#/assets/` in the address. You can also give the Assistant an existing gateway image reference beginning with `/uploads/` or `/generated/`. Don’t paste the full preview link with session parameters. Finding the record does not mean the Assistant has seen the image; describe any details that matter.
- **Example model choices:** For one reference photo, look at Kolors on SiliconFlow. For edits guided by several photos, the same provider’s Qwen Image Edit 2509 lists up to three. To split one image into layers instead of creating a new image, ask the Assistant for a Seedream 5.5 layer-decomposition proposal using that existing work.
- **Just improving the wording?** Open **Prompt Copilot** on either generation page. Put exact lettering or dialogue in quotes; include what you want to exclude in the description, such as no watermark. Only set a separate negative prompt or output format when the chosen model supports it. Compare the preview to the original, then choose **Apply prompt** or **Keep original**. If the draft cannot be approved for applying, your original remains available; adjust your request or edit it yourself. Applying changes only the main prompt, not a separate negative prompt, the model, parameters or references. It does not submit a job.
- **Want model advice too?** On Generate Image, choose the operation and references, then open **Plan with Assistant**. It checks recommendations against the operation and reference roles and counts, without uploading or reading the media. It won’t switch a model you selected explicitly. Prompt Copilot omits model advice it has not checked for image references; use planning instead. For a title-only change, you can ask the planner: “Change the title ‘Afternoon coffee’ to ‘Winter warmth’, keep everything else unchanged.” A plan that fails its checks cannot be applied either. Check the lettering and restrictions before applying, then inspect the generated work as well.

On Generate Image, switching the provider, model or operation with references or pending files selected brings up a confirmation. Accepting clears them and may reset model-specific settings. Cancel to keep your settings and references; switching does not clear the main prompt.

## Plan a short video

- **Starting from text:** Pick a text-to-video model. Describe the subject, its movement and the camera, e.g. “Five-second landscape shot: the white cup stays still, steam rises slowly, the camera pulls back from the rim. No cuts.” Use a duration and framing offered by that model.
- **Starting from a particular photo:** On **Generate Video**, choose a model and mode with a first-frame input, then put the photo in that slot. If the ending composition matters, check for a last-frame input. If the photo is a guide to a subject or look rather than a required opening frame, look for a reference-media mode instead. Multiple images, audio and video references depend on the model. For a provider that accepts only public URLs, an administrator must configure a reference relay before sending stored images. The provider receives a temporary link to the picture, so use only material you can share with that provider.
- **Two catalog examples:** Agnes Video 2.5 Flash lists 720P text, keyframe and reference modes. Wan 2.2 Fast on Pollinations lists five-second, silent 480p video from text or a first frame, with an optional last frame. Check your Studio’s model and input fields; the catalog does not establish account access.

## Review, submit or withdraw

1. When you ask for generation in chat, look for a **proposal card**. Read the prompt, expand the parameters and check the provider, model, size, duration, references and possible charges. Without a proposal card, there is no new proposal to confirm. Adjust the request or pick an appropriate model and try again. Check any already-confirmed job rather than submitting it twice.
2. To adjust the poster, say “Revise this proposal: leave the left half empty for the headline; keep everything else.” Or use **Edit proposal** on the card. Review the latest version after changes. To leave it unsubmitted, choose **Withdraw**.
3. Only when you are ready, tick the required acknowledgements and select **Confirm and submit**. On a generation form, use that form’s submit button instead; you don’t need a chat proposal. Stopping the assistant or closing chat does not cancel a submitted media job.
4. Use **View task details** on the card to follow the same job through queuing, generation and retrieval. A job ID is not a finished file. Once the work is available, follow **View work**, or open **Assets** to view and download it. For help, try “Check my latest failed video job. Did it fail at submission or while saving?”

## If you get stuck

| What you see | What to do |
| --- | --- |
| Chat is unavailable, or there is text but no proposal card | Check the Assistant switch, chat endpoint and model. **Search local knowledge** is available when chat is not configured. For an unrecognized tool instruction, choose a chat model that supports tool calls. |
| You can’t confirm the proposal | Read the reason on the card: disabled provider, missing credentials, charging not allowed, or a changed model or reference. Resolve the cause, choose **Review current settings**, and read the new version. |
| A reference is rejected or an input is missing | On the generation form, check the selected operation’s allowed roles, formats and number of inputs. Use a relay only if required. Don’t make private images public or change a filename extension to bypass a limit. |
| A job is queued, failed or has no file | Open the original record in **Jobs**. For 401/403, check provider credentials and model access; for 429, wait for the rate limit. For a stuck queue, look at the queue and worker in **Diagnostics**. After a timeout, uncertain submission or failed download, check the original job and provider record before submitting again. A second submission can incur a second charge. |

<details>
<summary>For administrators: the server cannot securely save a connection check</summary>

Check the private folder that contains the database (`ANGEMEDIA_DB_FILE`) before replacing the provider API key. The service account must be able to read, write and create hard links there. On Linux, only that account should be able to read or write the connection check’s key file (`0600`). Do not grant everyone access or put the database in an upload or output folder.

- **Docker Compose:** The default named volume stores `/app/state`. If you use a custom mount, the API and worker must share the same private state.
- **fnOS package:** Keep the application’s own `${TRIM_PKGVAR}/state` directory rather than a public media share.
- **WSL:** Prefer an ext4 directory under your Linux home. Some `/mnt/c` mounts do not preserve Linux permissions, so a file may remain accessible to others after `chmod 600`. On **native Windows**, restrict a private NTFS directory with Windows ACLs instead.

For an existing installation, stop the API and worker, create a consistent database backup using SQLite’s backup feature, then move the private state (such as the database, configuration and quota files). Do not copy a database while it is being written to, or change its path and start with an empty database. If you are only fixing the state directory, keep the existing accessible absolute paths for `OUTPUT_DIR` and `UPLOAD_DIR`, and keep `PUBLIC_BASE_URL` unchanged. If media files also live inside the state directory, plan a full deployment migration first: check the absolute media paths, access URL and recovery steps rather than moving the whole directory blindly. Keep the original data, and confirm that existing works can still be previewed and downloaded before resuming normal use. After fixing storage, refresh the catalog; there’s no need to submit a generation job. The account list neither restricts the selection of supported models nor guarantees successful generation.

</details>

**Looking up public information?** [Web search](ASSISTANT_WEB_SEARCH.md) is optional, off by default, and requires a configured search backend. Only that turn’s approved question goes to the search service. Leave out job IDs, keys and logs. Results are excerpts, not proof of access. Select a specific media model, request generation or troubleshoot locally in a separate turn. Turning search off does not make normal chat offline: it still uses the configured chat service.

## Write a brief that is easy to verify

- Set the poster's orientation, focal point and title area before drafting. Quote the exact lettering. If no compatible size is suggested, choose a supported canvas in the generation form.
- Separate what stays, changes and goes: “Keep the mug shape and label, change only the tablecloth to blue, remove the old subtitle.” State the old and new artwork copy explicitly; compare the original and the working prompt.
- For a series, reuse a clear reference and a short set of identity details, such as hair, outline and costume markings. Change only the desired scene or pose. Treat identity, type and dimensions as details to check, not guaranteed output.
- For video, describe endpoints, action and camera, including cuts if wanted. Prompt Copilot may use the selected reference roles and counts; it does not upload those files or send their paths as prompt text. Media is sent according to the selected operation when you submit generation.
- A local suggestion may keep a complex original unchanged. Continue with a configured language model if you need a rewrite. Applying a suggestion fills only the main prompt; the translated preview is a reading aid, not a substitute for checking the actual draft.
