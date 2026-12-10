"""Fetch a provider's model catalog without persisting credentials or model choices."""

import httpx

from .ai_catalog import BUILTINS
from .config import AIModel, AIProvider


class ModelCatalogError(ValueError):
    pass


async def fetch_models(http: httpx.AsyncClient, provider: AIProvider, key: str) -> list[dict]:
    builtin = BUILTINS.get(provider.builtin_id) if provider.source == "builtin" else None
    if builtin and builtin.model_fetch == "bedrock":
        raise ModelCatalogError("Bedrock 暂不支持拉取模型目录，请手动添加模型 ID")
    base = provider.effective_api_base
    protocol = provider.effective_protocol
    if protocol == "gemini":
        url = f"{base}/models"
        headers = {"x-goog-api-key": key}
    elif protocol == "anthropic":
        url = f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    else:
        url = f"{base}/models"
        headers = {"authorization": f"Bearer {key}"}
    models = {}
    params = {}
    # Google and Anthropic paginate their catalogs. Keep one overall 15 second deadline
    # in the API handler; each request also has its own HTTP timeout.
    seen_pages = set()
    try:
        for _ in range(100):
            response = await http.get(url, headers=headers, params=params, timeout=15)
            response.raise_for_status()
            payload = response.json()
            entries = payload["models" if protocol == "gemini" else "data"]
            if not isinstance(entries, list):
                raise ValueError("invalid model list")
            for entry in entries:
                identifier = (
                    entry["name"].removeprefix("models/") if protocol == "gemini" else entry["id"]
                )
                name = entry.get("displayName" if protocol == "gemini" else "display_name")
                if not name and protocol != "gemini":
                    name = entry.get("name")
                model = AIModel(id=identifier, name=name or identifier)
                models[model.id] = model.model_dump(exclude_none=True)
            if protocol == "gemini" and payload.get("nextPageToken"):
                params = {"pageToken": payload["nextPageToken"]}
            elif protocol == "anthropic" and payload.get("has_more"):
                params = {"after_id": payload["last_id"]}
            else:
                return list(models.values())
            page = tuple(params.items())
            if page in seen_pages:
                break
            seen_pages.add(page)
    except httpx.TimeoutException:
        raise ModelCatalogError("获取模型超时（15 秒），请重试或手动添加") from None
    except httpx.HTTPStatusError as exc:
        raise ModelCatalogError(
            f"模型服务返回 HTTP {exc.response.status_code}，请检查 API 地址和密钥"
        ) from None
    except httpx.RequestError:
        raise ModelCatalogError("无法连接模型服务，请检查 API 地址或手动添加") from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ModelCatalogError("模型服务返回的目录格式无效，请手动添加模型") from None
    raise ModelCatalogError("模型目录分页异常，请手动添加模型")
