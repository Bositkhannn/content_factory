import os
import re
import time
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]


def is_youtube_configured() -> bool:
    return all(
        os.getenv(k, "").strip()
        for k in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")
    )


def get_youtube_client():
    creds = Credentials(
        token=None,
        refresh_token=os.getenv("YOUTUBE_REFRESH_TOKEN", "").strip(),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.getenv("YOUTUBE_CLIENT_ID", "").strip(),
        client_secret=os.getenv("YOUTUBE_CLIENT_SECRET", "").strip(),
        scopes=SCOPES,
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


def _get_my_channel_id(youtube) -> str:
    res = youtube.channels().list(part="id", mine=True).execute()
    items = res.get("items", [])
    if not items:
        raise RuntimeError("У этого Google-аккаунта не найден YouTube-канал")
    return items[0]["id"]


def fetch_unhandled_comments(handled_ids: set[str], max_results: int = 25) -> list[dict]:
    youtube = get_youtube_client()
    my_channel_id = _get_my_channel_id(youtube)

    res = youtube.commentThreads().list(
        part="snippet",
        allThreadsRelatedToChannelId=my_channel_id,
        maxResults=max_results,
        order="time",
        textFormat="plainText",
    ).execute()

    comments = []
    for item in res.get("items", []):
        top = item.get("snippet", {}).get("topLevelComment", {})
        comment_id = top.get("id", "").strip()
        snippet = top.get("snippet", {})
        author_id = snippet.get("authorChannelId", {}).get("value", "")
        text = " ".join(str(snippet.get("textDisplay", "")).split())

        if not comment_id or not text:
            continue
        # Игнорируем собственные комментарии канала и уже обработанные
        if author_id == my_channel_id or comment_id in handled_ids:
            continue

        comments.append({
            "id": comment_id,
            "author": snippet.get("authorDisplayName", "Подписчик"),
            "text": text[:280],
        })

    return comments


def reply_to_comment(parent_comment_id: str, reply_text: str) -> bool:
    try:
        youtube = get_youtube_client()
        youtube.comments().insert(
            part="snippet",
            body={
                "snippet": {
                    "parentId": parent_comment_id,
                    "textOriginal": reply_text.strip(),
                }
            },
        ).execute()
        print(f"[YOUTUBE] Ответ подписчику на комментарий {parent_comment_id} отправлен")
        return True
    except Exception as e:
        print(f"[YOUTUBE] Не удалось ответить на комментарий: {e}")
        return False


def _clean_title(title: str) -> str:
    cleaned = re.sub(r"#\S+", "", title).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (cleaned or title.strip())[:100]


def _extract_tags(hashtags: list[str] | str) -> list[str]:
    raw = hashtags.split() if isinstance(hashtags, str) else list(hashtags or [])
    tags = []
    total_len = 0
    for item in raw:
        tag = str(item).strip().lstrip("#")
        if not tag:
            continue
        if total_len + len(tag) + 1 > 450:
            break
        tags.append(tag)
        total_len += len(tag) + 1
    return tags


def upload_short(
    video_path: str,
    title: str,
    description: str,
    hashtags: list[str] | str,
    pinned_comment: str = "",
    privacy_status: str = "public",
) -> dict:
    youtube = get_youtube_client()

    clean_title = _clean_title(title)
    hashtags_str = hashtags if isinstance(hashtags, str) else " ".join(hashtags or [])
    if "#shorts" not in hashtags_str.lower():
        hashtags_str = f"{hashtags_str} #shorts".strip()

    full_description = f"{description.strip()}\n\n{hashtags_str}".strip()[:5000]
    tags = _extract_tags(hashtags)

    body = {
        "snippet": {
            "title": clean_title,
            "description": full_description,
            "tags": tags,
            "categoryId": "22",
            "defaultLanguage": "ru",
            "defaultAudioLanguage": "ru",
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(video_path, mimetype="video/mp4", chunksize=-1, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    for attempt in range(1, 5):
        try:
            print(f"[YOUTUBE] Загрузка видео на канал (попытка {attempt})...")
            while response is None:
                _, response = request.next_chunk()
            break
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and attempt < 4:
                wait = 3 * attempt
                print(f"[YOUTUBE] Временная ошибка {e.resp.status}, повтор через {wait}с...")
                time.sleep(wait)
                continue
            raise

    video_id = response["id"]
    url = f"https://youtube.com/shorts/{video_id}"
    print(f"[YOUTUBE] Опубликовано: {url}")

    comment_posted = False
    if pinned_comment and privacy_status == "public":
        try:
            time.sleep(5)
            youtube.commentThreads().insert(
                part="snippet",
                body={
                    "snippet": {
                        "videoId": video_id,
                        "topLevelComment": {
                            "snippet": {
                                "textOriginal": pinned_comment.strip(),
                            }
                        },
                    }
                },
            ).execute()
            comment_posted = True
            print("[YOUTUBE] Первый вовлекающий комментарий опубликован")
        except Exception as e:
            print(f"[YOUTUBE] Не удалось оставить комментарий (видео загружено): {e}")

    return {
        "video_id": video_id,
        "url": url,
        "comment_posted": comment_posted,
    }
