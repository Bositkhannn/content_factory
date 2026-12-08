import base64
import os
import subprocess
import time
import requests
import config

PRIMARY_CF_MODEL = "@cf/black-forest-labs/flux-1-schnell"
FALLBACK_CF_MODEL = "@cf/bytedance/stable-diffusion-xl-lightning"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _get_cloudflare_creds() -> tuple[str, str]:
    account_id = (
        getattr(config, "CLOUDFLARE_ACCOUNT_ID", "")
        or os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
    ).strip()
    api_token = (
        getattr(config, "CLOUDFLARE_API_TOKEN", "")
        or os.getenv("CLOUDFLARE_API_TOKEN", "")
    ).strip()
    if not account_id or not api_token:
        raise RuntimeError(
            "Не заданы CLOUDFLARE_ACCOUNT_ID или CLOUDFLARE_API_TOKEN"
        )
    return account_id, api_token


def _save_as_png(raw_bytes: bytes, output_path: str) -> None:
    if not raw_bytes or len(raw_bytes) < 1000:
        raise RuntimeError("Получен пустой или повреждённый файл изображения")

    if raw_bytes.startswith(PNG_SIGNATURE):
        with open(output_path, "wb") as f:
            f.write(raw_bytes)
        return

    tmp_path = output_path + ".tmp.jpg"
    try:
        with open(tmp_path, "wb") as f:
            f.write(raw_bytes)

        res = subprocess.run(
            [
                config.get_ffmpeg_path(),
                "-y",
                "-i", tmp_path,
                "-frames:v", "1",
                output_path,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0 or not os.path.isfile(output_path):
            raise RuntimeError(
                f"FFmpeg не смог конвертировать картинку в PNG: {res.stderr[-250:]}"
            )
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def _request_cf_image(
    account_id: str,
    api_token: str,
    model: str,
    prompt: str,
) -> bytes:
    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }

    clean_prompt = " ".join(str(prompt).split())[:2000]
    if "flux-1-schnell" in model:
        steps = min(max(int(getattr(config, "CLOUDFLARE_FLUX_STEPS", 4)), 1), 8)
        payload = {"prompt": clean_prompt, "steps": steps}
    else:
        payload = {"prompt": clean_prompt, "num_steps": 4}

    res = requests.post(url, headers=headers, json=payload, timeout=60)
    if res.status_code != 200:
        raise RuntimeError(f"HTTP {res.status_code}: {res.text[:250]}")

    content_type = res.headers.get("Content-Type", "").lower()
    if "application/json" in content_type:
        data = res.json()
        if data.get("success") is False:
            raise RuntimeError(f"Cloudflare API error: {data.get('errors')}")
        b64_img = (data.get("result") or {}).get("image")
        if not b64_img:
            raise RuntimeError("В ответе Cloudflare отсутствует поле result.image")
        return base64.b64decode(b64_img)

    if content_type.startswith("image/"):
        return res.content

    raise RuntimeError(f"Неожиданный Content-Type от Cloudflare: {content_type}")


def generate_images(
    prompts: list[str],
    output_folder: str,
    on_progress=None,
) -> list[str]:
    account_id, api_token = _get_cloudflare_creds()
    primary_model = getattr(config, "CLOUDFLARE_IMAGE_MODEL", PRIMARY_CF_MODEL)
    models = [primary_model]
    if FALLBACK_CF_MODEL not in models:
        models.append(FALLBACK_CF_MODEL)

    os.makedirs(output_folder, exist_ok=True)
    total = len(prompts)
    saved_paths: list[str] = []
    last_error = "неизвестная ошибка"

    for idx, prompt in enumerate(prompts, start=1):
        out_path = os.path.join(output_folder, f"scene_{idx:02d}.png")
        success = False

        for model in models:
            short_name = model.rsplit("/", 1)[-1]
            for attempt in range(1, 3):
                try:
                    print(f"[IMAGE] Сцена {idx}/{total} -> {short_name} (попытка {attempt})...")
                    img_bytes = _request_cf_image(account_id, api_token, model, prompt)
                    _save_as_png(img_bytes, out_path)
                    saved_paths.append(out_path)
                    print(f"[IMAGE] Сцена {idx}/{total} сохранена ({len(img_bytes) // 1024} КБ)")
                    success = True
                    break
                except Exception as e:
                    last_error = f"{short_name}: {e}"
                    print(f"[IMAGE] Сцена {idx}/{total} ошибка ({last_error})")
                    if attempt < 2:
                        time.sleep(2.0 * attempt)
            if success:
                break

        if on_progress:
            on_progress(idx, total)

    if not saved_paths:
        raise RuntimeError(
            f"Cloudflare не сгенерировал ни одного изображения -> {last_error}"
        )

    return saved_paths
