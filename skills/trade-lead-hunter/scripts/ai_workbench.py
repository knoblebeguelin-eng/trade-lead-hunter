#!/usr/bin/env python3
"""In-Dashboard AI Workbench & Background Task Engine (Python 3.9+ stdlib only).

Powers one-click foreign-trade workflows directly from the Chinese visual CRM dashboard:
  1. 开始寻找客户 (find_leads)      : profile sync -> multilingual search + AI web search + optional Maps -> enrich -> MX verify
  2. AI 分析客户 (score_leads)      : website snapshot enrichment -> 5-dimension 100-pt ICP scoring, grading & hook extraction
  3. 生成开发信 (generate_drafts)   : personalized cold & follow-up drafts for A/B leads + compliance lint validation
  4. 分析客户回复 (analyze_replies) : optional IMAP sync -> deep buyer intent & Chinese summary + isolated kind:reply drafts
  5. 生成今日跟进计划 (daily_plan)   : urgent inquiries, 3-7d due follow-ups, today's cold quota, and paused review items

Supports dual AI backends without external pip dependencies:
  - Local logged-in AI coding assistant CLIs (`claude`, `codex`, `gemini`) via safe stdin->stdout subprocesses (no Bash/write bypass)
  - Built-in HTTP API client (DeepSeek, OpenAI-compatible, Google Gemini, Anthropic Claude)
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import html
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (DEMO_MARKER, FIELDS, REPLY_INTENTS, SKILL_DIR, STATUSES,  # noqa: E402
                     Campaign, domain_of, has_contact_hold, is_platform,
                     is_suppressed, join_list, load_app_config, normalize_grade,
                     normalize_score, normalize_status, normalize_url, now,
                     parse_email_tokens, safe_score_float, save_app_config,
                     slug, split_list, today, upsert)
from _credentials import delete_secret, get_secret, sanitize_secrets, set_secret  # noqa: E402
import enrich as enrich_mod  # noqa: E402
import inbox as inbox_mod  # noqa: E402
import send as send_mod  # noqa: E402
import verify_emails as verify_mod  # noqa: E402

# Hooks for deterministic offline unit tests
AI_CALL_HOOK: Callable[[str, bool, dict], str] | None = None
WEB_SEARCH_HOOK: Callable[[str, int], list[dict]] | None = None

PROVIDER_PRESETS = {
    "deepseek": {
        "label": "DeepSeek API（国内直连 · 高性价比）",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
    },
    "openai_compat": {
        "label": "OpenAI / 通义千问 / 硅基流动 / Ollama 兼容接口",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
    },
    "gemini": {
        "label": "Google Gemini API（支持 Google 联网搜索增强）",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-2.5-flash",
    },
    "anthropic": {
        "label": "Anthropic Claude API",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-sonnet-4-5",
    },
}

DEFAULT_AI_SETTINGS = {
    "mode": "auto",            # auto | cli | api
    "cli_agent": "auto",       # auto | claude | codex | gemini
    "api_provider": "deepseek",
    "api_base_url": "https://api.deepseek.com/v1",
    "api_model": "deepseek-chat",
    "verified_sig": "",
    "error_sig": "",
    "last_error_kind": "",
    "last_error_msg": "",
}

AI_CRED_KEY = "ai:api_key"

AI_STATE_LABELS = {
    "unconfigured": "未配置",
    "untested": "待测试",
    "ready": "已就绪",
    "not_logged_in": "未登录",
    "permission_denied": "权限不足",
    "timeout": "请求超时",
    "connection_error": "连接失败",
}

NOISE_DOMAINS = {
    "alibaba.com", "aliexpress.com", "made-in-china.com", "globalsources.com", "dhgate.com",
    "indiamart.com", "ec21.com", "tradekey.com", "thomasnet.com", "kompass.com", "europages.com",
    "europages.de", "europages.fr", "europages.es", "europages.it", "europages.pl", "wlw.de",
    "werliefertwas.de", "gelbeseiten.de", "yelp.com", "yellowpages.com", "yell.com",
    "trustpilot.com", "glassdoor.com", "crunchbase.com", "zoominfo.com", "dnb.com", "apollo.io",
    "rocketreach.co", "lusha.com", "wikipedia.org", "wikimedia.org", "wikidata.org",
    "reddit.com", "quora.com", "medium.com", "pinterest.com", "bing.com", "duckduckgo.com",
    "microsoft.com", "apple.com", "cloudflare.com", "amazonaws.com", "github.com", "gitlab.com",
}

COUNTRY_MARKETS = {
    "germany": {"country": "Germany", "cn": "德国", "lang": "German",
                "terms": ["Großhandel", "Importeur", "Fachgroßhandel", "Distributor", "wholesaler"]},
    "德国": {"country": "Germany", "cn": "德国", "lang": "German",
           "terms": ["Großhandel", "Importeur", "Fachgroßhandel", "Distributor", "wholesaler"]},
    "poland": {"country": "Poland", "cn": "波兰", "lang": "Polish",
               "terms": ["hurtownia", "importer", "dystrybutor", "wholesaler"]},
    "波兰": {"country": "Poland", "cn": "波兰", "lang": "Polish",
           "terms": ["hurtownia", "importer", "dystrybutor", "wholesaler"]},
    "france": {"country": "France", "cn": "法国", "lang": "French",
               "terms": ["grossiste", "importateur", "distributeur", "fournisseur B2B"]},
    "法国": {"country": "France", "cn": "法国", "lang": "French",
           "terms": ["grossiste", "importateur", "distributeur", "fournisseur B2B"]},
    "spain": {"country": "Spain", "cn": "西班牙", "lang": "Spanish",
              "terms": ["mayorista", "importador", "distribuidor", "suministros"]},
    "西班牙": {"country": "Spain", "cn": "西班牙", "lang": "Spanish",
            "terms": ["mayorista", "importador", "distribuidor", "suministros"]},
    "mexico": {"country": "Mexico", "cn": "墨西哥", "lang": "Spanish",
               "terms": ["mayorista", "importadora", "distribuidor", "comercializadora"]},
    "墨西哥": {"country": "Mexico", "cn": "墨西哥", "lang": "Spanish",
            "terms": ["mayorista", "importadora", "distribuidor", "comercializadora"]},
    "italy": {"country": "Italy", "cn": "意大利", "lang": "Italian",
              "terms": ["ingrosso", "importatore", "distributore", "fornitore"]},
    "意大利": {"country": "Italy", "cn": "意大利", "lang": "Italian",
            "terms": ["ingrosso", "importatore", "distributore", "fornitore"]},
    "netherlands": {"country": "Netherlands", "cn": "荷兰", "lang": "Dutch",
                    "terms": ["groothandel", "importeur", "distributeur", "wholesaler"]},
    "荷兰": {"country": "Netherlands", "cn": "荷兰", "lang": "Dutch",
           "terms": ["groothandel", "importeur", "distributeur", "wholesaler"]},
    "brazil": {"country": "Brazil", "cn": "巴西", "lang": "Portuguese",
               "terms": ["atacadista", "importadora", "distribuidora"]},
    "巴西": {"country": "Brazil", "cn": "巴西", "lang": "Portuguese",
           "terms": ["atacadista", "importadora", "distribuidora"]},
    "uae": {"country": "United Arab Emirates", "cn": "阿联酋", "lang": "English",
            "terms": ["trading LLC Dubai", "wholesaler Dubai", "distributor UAE", "importer UAE"]},
    "united arab emirates": {"country": "United Arab Emirates", "cn": "阿联酋", "lang": "English",
                             "terms": ["trading LLC Dubai", "wholesaler Dubai", "distributor UAE"]},
    "阿联酋": {"country": "United Arab Emirates", "cn": "阿联酋", "lang": "English",
            "terms": ["trading LLC Dubai", "wholesaler Dubai", "distributor UAE", "importer UAE"]},
    "迪拜": {"country": "United Arab Emirates", "cn": "阿联酋", "lang": "English",
           "terms": ["trading LLC Dubai", "wholesaler Dubai", "distributor Dubai"]},
    "saudi arabia": {"country": "Saudi Arabia", "cn": "沙特阿拉伯", "lang": "English",
                     "terms": ["trading company Riyadh", "wholesaler Saudi Arabia", "distributor Jeddah"]},
    "沙特": {"country": "Saudi Arabia", "cn": "沙特阿拉伯", "lang": "English",
           "terms": ["trading company Riyadh", "wholesaler Saudi Arabia", "distributor Jeddah"]},
    "uk": {"country": "United Kingdom", "cn": "英国", "lang": "English",
           "terms": ["trade supplier UK", "wholesaler UK", "distributor Ltd UK", "importer UK"]},
    "united kingdom": {"country": "United Kingdom", "cn": "英国", "lang": "English",
                       "terms": ["trade supplier UK", "wholesaler UK", "distributor Ltd UK"]},
    "英国": {"country": "United Kingdom", "cn": "英国", "lang": "English",
           "terms": ["trade supplier UK", "wholesaler UK", "distributor Ltd UK", "importer UK"]},
    "usa": {"country": "United States", "cn": "美国", "lang": "English",
            "terms": ["wholesale distributor USA", "importer distributor", "B2B supplier wholesale"]},
    "united states": {"country": "United States", "cn": "美国", "lang": "English",
                      "terms": ["wholesale distributor USA", "importer distributor", "wholesale supply"]},
    "美国": {"country": "United States", "cn": "美国", "lang": "English",
           "terms": ["wholesale distributor USA", "importer distributor", "wholesale supply"]},
    "australia": {"country": "Australia", "cn": "澳大利亚", "lang": "English",
                  "terms": ["wholesaler Pty Ltd Australia", "importer distributor Australia"]},
    "澳大利亚": {"country": "Australia", "cn": "澳大利亚", "lang": "English",
             "terms": ["wholesaler Pty Ltd Australia", "importer distributor Australia"]},
    "japan": {"country": "Japan", "cn": "日本", "lang": "Japanese",
              "terms": ["卸売", "輸入商社", "専門商社", "distributor Japan"]},
    "日本": {"country": "Japan", "cn": "日本", "lang": "Japanese",
           "terms": ["卸売", "輸入商社", "専門商社", "distributor Japan"]},
}

BOT_CHALLENGE_PATTERNS = re.compile(
    r"(verify you are human|are you a robot|captcha|g-recaptcha|hcaptcha|cf-turnstile|"
    r"anomaly-modal|unusual traffic|automated requests|bot check)",
    re.I,
)


def mask_api_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    return "********"


def detect_cli_agents() -> list[dict]:
    specs = [
        ("claude", "Claude Code CLI"),
        ("codex", "OpenAI Codex CLI"),
        ("gemini", "Google Gemini CLI"),
    ]
    out = []
    for cmd, label in specs:
        path = shutil.which(cmd)
        out.append({"id": cmd, "label": label, "available": bool(path), "path": path or ""})
    return out


def get_ai_settings(include_secret: bool = False) -> dict:
    cfg = load_app_config()
    saved = cfg.get("ai_settings") if isinstance(cfg.get("ai_settings"), dict) else {}
    merged = dict(DEFAULT_AI_SETTINGS)
    for k in DEFAULT_AI_SETTINGS:
        if k in saved and saved[k] is not None:
            merged[k] = str(saved[k]).strip()

    # Migrate any legacy plaintext api_key from config.json into OS Credential Manager
    legacy_key = str(saved.get("api_key") or "").strip()
    if legacy_key and "****" not in legacy_key:
        set_secret(AI_CRED_KEY, legacy_key)
        cleaned_saved = {k: merged[k] for k in DEFAULT_AI_SETTINGS}
        save_app_config({"ai_settings": cleaned_saved})

    raw_key = get_secret(AI_CRED_KEY)
    merged["has_api_key"] = bool(raw_key)
    merged["api_key_masked"] = mask_api_key(raw_key)
    merged["credential_store"] = "本机凭据管理器"
    if include_secret:
        merged["api_key"] = raw_key
    return merged


def save_ai_settings(updates: dict) -> dict:
    cur = get_ai_settings(include_secret=True)
    for k in ("mode", "cli_agent", "api_provider", "api_base_url", "api_model"):
        if k in updates and updates[k] is not None:
            cur[k] = str(updates[k]).strip()
    if updates.get("clear_api_key"):
        delete_secret(AI_CRED_KEY)
        cur["api_key"] = ""
    elif "api_key" in updates and updates["api_key"] is not None:
        incoming_key = str(updates["api_key"]).strip()
        # Empty or masked placeholder preserves existing secret in OS Credential Manager
        if incoming_key and "****" not in incoming_key:
            set_secret(AI_CRED_KEY, incoming_key)
            cur["api_key"] = incoming_key
    if cur["mode"] not in ("auto", "cli", "api"):
        cur["mode"] = "auto"
    if cur["api_provider"] in PROVIDER_PRESETS and not cur["api_base_url"]:
        cur["api_base_url"] = PROVIDER_PRESETS[cur["api_provider"]]["base_url"]
    if cur["api_provider"] in PROVIDER_PRESETS and not cur["api_model"]:
        cur["api_model"] = PROVIDER_PRESETS[cur["api_provider"]]["default_model"]
    to_store = {k: cur[k] for k in DEFAULT_AI_SETTINGS}
    save_app_config({"ai_settings": to_store})
    return get_ai_settings(include_secret=False)


def _compute_engine_sig(chosen: dict, s: dict) -> str:
    if chosen.get("kind") == "cli":
        raw = f"cli|{chosen.get('id')}|{chosen.get('path')}"
    elif chosen.get("kind") == "api":
        prov = s.get("api_provider") or "openai_compat"
        preset = PROVIDER_PRESETS.get(prov, PROVIDER_PRESETS["openai_compat"])
        base = (s.get("api_base_url") or preset["base_url"]).rstrip("/")
        model = s.get("api_model") or preset["default_model"]
        kh = hashlib.sha256((s.get("api_key") or "").encode("utf-8")).hexdigest()[:20]
        raw = f"api|{prov}|{base}|{model}|{kh}"
    else:
        return ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _record_engine_outcome(sig: str, ok: bool, error_kind: str = "", error_msg: str = "") -> None:
    if not sig:
        return
    cfg = load_app_config()
    saved = dict(DEFAULT_AI_SETTINGS)
    if isinstance(cfg.get("ai_settings"), dict):
        for k in DEFAULT_AI_SETTINGS:
            if cfg["ai_settings"].get(k) is not None:
                saved[k] = str(cfg["ai_settings"][k]).strip()
    if ok:
        saved["verified_sig"] = sig
        saved["error_sig"] = ""
        saved["last_error_kind"] = ""
        saved["last_error_msg"] = ""
    else:
        if saved.get("verified_sig") == sig:
            saved["verified_sig"] = ""
        saved["error_sig"] = sig
        saved["last_error_kind"] = error_kind or "connection_error"
        saved["last_error_msg"] = error_msg[:260]
    save_app_config({"ai_settings": saved})


def classify_ai_error(raw_msg: str, http_code: int = 0, is_timeout: bool = False, *secrets: str) -> tuple[str, str]:
    clean = sanitize_secrets(raw_msg, *secrets).strip()
    low = clean.lower()
    if is_timeout or http_code in (408, 504) or any(
        w in low for w in ("timed out", "timeout", "deadline exceeded", "超时")
    ):
        return "timeout", f"AI 引擎请求超时：{clean}"
    if http_code == 401 or any(
        w in low for w in (
            "not logged in", "login required", "please log in", "please sign in",
            "auth login", "unauthenticated", "unauthorized", "invalid api key",
            "invalid_api_key", "incorrect api key", "authentication", "未登录", "尚未登录",
        )
    ):
        return "not_logged_in", f"AI 引擎未登录或身份凭证无效：{clean}"
    if http_code == 403 or any(
        w in low for w in (
            "permission denied", "permission_denied", "insufficient_quota",
            "insufficient permissions", "access denied", "forbidden",
            "quota exceeded", "billing", "权限不足", "无权限",
        )
    ):
        return "permission_denied", f"AI 引擎权限不足：{clean}"
    return "connection_error", f"AI 引擎连接失败：{clean}"


def resolve_active_engine(settings: dict | None = None) -> dict:
    """Determine which AI backend is selected and its verified/untested/error lifecycle state."""
    if AI_CALL_HOOK is not None:
        return {
            "configured": True, "ready": True, "state": "ready", "status_label": "已就绪",
            "kind": "hook", "id": "test_hook", "label": "测试模拟 AI 引擎",
            "web_capable": True, "sig": "hook", "error_kind": "", "error_detail": "",
        }
    s = settings or get_ai_settings(include_secret=True)
    if "api_key" not in s:
        s = get_ai_settings(include_secret=True)
    clis = {x["id"]: x for x in detect_cli_agents() if x["available"]}
    has_api = bool(s.get("api_key"))

    def _pick_cli() -> dict | None:
        pref = s.get("cli_agent") or "auto"
        if pref != "auto":
            c = clis.get(pref)
            return {
                "kind": "cli", "id": c["id"], "path": c["path"],
                "label": c["label"], "web_capable": True,
            } if c else None
        for cid in ("claude", "codex", "gemini"):
            if cid in clis:
                c = clis[cid]
                return {
                    "kind": "cli", "id": c["id"], "path": c["path"],
                    "label": c["label"], "web_capable": True,
                }
        return None

    def _pick_api() -> dict | None:
        if not has_api:
            return None
        prov = s.get("api_provider") or "openai_compat"
        preset = PROVIDER_PRESETS.get(prov, PROVIDER_PRESETS["openai_compat"])
        model = s.get("api_model") or preset["default_model"]
        return {
            "kind": "api", "id": prov,
            "label": f"{preset['label'].split('（')[0]} ({model})",
            "web_capable": (prov == "gemini"),
        }

    def _unconfigured(msg: str) -> dict:
        return {
            "configured": False, "ready": False, "state": "unconfigured",
            "status_label": AI_STATE_LABELS["unconfigured"],
            "kind": "none", "id": "none", "label": msg, "web_capable": False,
            "sig": "", "error_kind": "", "error_detail": "",
        }

    mode = s.get("mode") or "auto"
    chosen = None
    if mode == "cli":
        chosen = _pick_cli()
        if not chosen:
            return _unconfigured("未检测到指定的本机 AI 助手 CLI（请在设置中切换或配置 API Key）")
    elif mode == "api":
        chosen = _pick_api()
        if not chosen:
            return _unconfigured("尚未填写 API Key（点击顶部“⚙️ AI 引擎”配置）")
    else:
        chosen = _pick_cli() or _pick_api()
        if not chosen:
            return _unconfigured("未检测到本机 AI 助手或 API Key（点击“⚙️ AI 引擎”一键配置）")

    sig = _compute_engine_sig(chosen, s)
    if s.get("verified_sig") and s.get("verified_sig") == sig:
        state = "ready"
        err_kind = ""
        err_detail = ""
    elif s.get("error_sig") and s.get("error_sig") == sig and s.get("last_error_kind") in AI_STATE_LABELS:
        state = s["last_error_kind"]
        err_kind = state
        err_detail = s.get("last_error_msg", "")
    else:
        state = "untested"
        err_kind = ""
        err_detail = ""

    return {
        **chosen,
        "configured": True,
        "ready": (state == "ready"),
        "state": state,
        "status_label": AI_STATE_LABELS.get(state, "待测试"),
        "sig": sig,
        "error_kind": err_kind,
        "error_detail": err_detail,
    }


def get_engine_status() -> dict:
    s = get_ai_settings(include_secret=False)
    active = resolve_active_engine()
    maps_ok = False
    try:
        import playwright.sync_api  # noqa: F401
        maps_ok = True
    except Exception:
        pass
    return {
        "settings": s,
        "active": active,
        "cli_agents": detect_cli_agents(),
        "provider_presets": PROVIDER_PRESETS,
        "maps_available": maps_ok,
    }


def extract_json_payload(text: str):
    """Extract a JSON object or array from an LLM response (handles markdown fences & surrounding prose)."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("AI 返回内容为空")
    # 1) Try fenced ```json ... ``` blocks first
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", raw, re.I):
        cand = m.group(1).strip()
        if cand:
            try:
                return json.loads(cand)
            except json.JSONDecodeError:
                pass
    # 2) Direct JSON parse
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    # 3) Balanced bracket scan for first valid {...} or [...]
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(raw):
        if ch in "{[":
            try:
                obj, _ = decoder.raw_decode(raw[idx:])
                return obj
            except json.JSONDecodeError:
                continue
    raise ValueError(f"AI 返回格式无法解析为 JSON：{raw[:240]}")


def call_ai(prompt: str, allow_web_search: bool = False, timeout: int = 180) -> str:
    """Invoke the active AI backend (CLI subprocess via stdin, or stdlib HTTPS API call)."""
    s = get_ai_settings(include_secret=True)
    eng = resolve_active_engine(s)
    clean_prompt = sanitize_secrets(prompt, s.get("api_key", ""))
    if AI_CALL_HOOK is not None:
        return AI_CALL_HOOK(clean_prompt, allow_web_search, s)
    if not eng.get("configured"):
        raise RuntimeError(
            "尚未检测到可用的 AI 引擎。请点击面板顶部“⚙️ AI 引擎”，选择本机已登录的 Claude Code / Codex / Gemini CLI，"
            "或填入 DeepSeek / OpenAI / Gemini API Key。"
        )

    sig = eng.get("sig", "")
    api_key = s.get("api_key", "")

    def _fail(raw_msg: str, http_code: int = 0, is_timeout: bool = False) -> None:
        ekind, cmsg = classify_ai_error(raw_msg, http_code, is_timeout, api_key)
        _record_engine_outcome(sig, ok=False, error_kind=ekind, error_msg=cmsg)
        raise RuntimeError(cmsg)

    if eng["kind"] == "cli":
        cid = eng["id"]
        exe = eng["path"]
        if cid == "claude":
            if allow_web_search:
                cmd = [exe, "-p", "--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch"]
            else:
                cmd = [exe, "-p", "--tools", ""]
        elif cid == "codex":
            cmd = [exe, "exec", "--skip-git-repo-check", "-s", "read-only", "-"]
        else:  # gemini CLI
            cmd = [exe, "-p", "Follow the instructions provided on stdin and output ONLY valid JSON."]

        try:
            proc = subprocess.run(
                cmd, input=clean_prompt, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            _fail(f"{eng['label']} 响应超时（>{timeout}s），请稍后重试或调小单批处理数量", is_timeout=True)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[:300]
            _fail(f"{eng['label']} 调用失败（退出码 {proc.returncode}）：{detail}")
        out = (proc.stdout or "").strip()
        if not out:
            _fail(f"{eng['label']} not logged in / 未返回结果，请确认已在终端完成登录")
        _record_engine_outcome(sig, ok=True)
        return out

    # HTTP API mode
    prov = s["api_provider"]
    base_url = (s["api_base_url"] or PROVIDER_PRESETS.get(prov, PROVIDER_PRESETS["openai_compat"])["base_url"]).rstrip("/")
    model = s["api_model"] or PROVIDER_PRESETS.get(prov, PROVIDER_PRESETS["openai_compat"])["default_model"]
    ctx = ssl.create_default_context()

    if prov == "gemini":
        url = f"{base_url}/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(api_key)}"
        payload: dict = {
            "contents": [{"role": "user", "parts": [{"text": clean_prompt}]}],
            "generationConfig": {"temperature": 0.2},
        }
        if allow_web_search:
            payload["tools"] = [{"google_search": {}}]
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", errors="replace")[:300]
            finally:
                e.close()
            _fail(f"Gemini API (HTTP {e.code})：{body}", http_code=e.code)
        except (TimeoutError, socket.timeout) as e:
            _fail(f"Gemini API 连接超时：{e}", is_timeout=True)
        except OSError as e:
            _fail(f"无法连接 Gemini API：{e}", is_timeout=("timed out" in str(e).lower()))
        cands = data.get("candidates") or []
        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
        text = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()
        if not text:
            _fail(f"Gemini API 未返回文本内容：{json.dumps(data, ensure_ascii=False)[:240]}")
        _record_engine_outcome(sig, ok=True)
        return text

    if prov == "anthropic":
        url = base_url if base_url.endswith("/messages") else f"{base_url}/messages"
        payload = {
            "model": model,
            "max_tokens": 4096,
            "temperature": 0.2,
            "messages": [{"role": "user", "content": clean_prompt}],
        }
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", errors="replace")[:300]
            finally:
                e.close()
            _fail(f"Anthropic API (HTTP {e.code})：{body}", http_code=e.code)
        except (TimeoutError, socket.timeout) as e:
            _fail(f"Anthropic API 连接超时：{e}", is_timeout=True)
        except OSError as e:
            _fail(f"无法连接 Anthropic API：{e}", is_timeout=("timed out" in str(e).lower()))
        blocks = data.get("content") or []
        text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
        if not text:
            _fail("Anthropic API 未返回文本内容")
        _record_engine_outcome(sig, ok=True)
        return text

    # Default: OpenAI-compatible (/v1/chat/completions -> DeepSeek, OpenAI, Qwen, SiliconFlow, Ollama)
    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": "You are an expert B2B foreign-trade research and sales assistant. Always follow output format instructions strictly."},
            {"role": "user", "content": clean_prompt},
        ],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="replace")[:300]
        finally:
            e.close()
        _fail(f"AI 接口 (HTTP {e.code})：{body}", http_code=e.code)
    except (TimeoutError, socket.timeout) as e:
        _fail(f"AI 接口连接超时 ({base_url})：{e}", is_timeout=True)
    except OSError as e:
        _fail(f"无法连接 AI 接口 ({base_url})：{e}", is_timeout=("timed out" in str(e).lower()))
    choices = data.get("choices") or []
    msg = (choices[0].get("message") or {}).get("content", "") if choices else ""
    if isinstance(msg, list):
        msg = "\n".join(x.get("text", "") for x in msg if isinstance(x, dict))
    text = str(msg).strip()
    if not text:
        _fail("AI 接口返回内容为空")
    _record_engine_outcome(sig, ok=True)
    return text


def call_ai_json(prompt: str, allow_web_search: bool = False, timeout: int = 180):
    text = call_ai(prompt, allow_web_search=allow_web_search, timeout=timeout)
    return extract_json_payload(text)


def test_ai_engine() -> dict:
    t0 = time.time()
    eng = resolve_active_engine()
    if not eng.get("configured"):
        raise RuntimeError(eng["label"])
    res = call_ai_json('请仅输出如下 JSON 对象，不要附加任何其他文字：{"ok": true, "greeting": "外贸猎客 AI 引擎连接正常"}',
                       allow_web_search=False, timeout=45)
    elapsed = round(time.time() - t0, 2)
    refreshed = resolve_active_engine()
    return {
        "ok": True,
        "engine": refreshed["label"],
        "state": refreshed["state"],
        "status_label": refreshed["status_label"],
        "elapsed_sec": elapsed,
        "reply": res.get("greeting", "OK") if isinstance(res, dict) else "OK",
    }


# ---------------- Built-in Multilingual Public Buyer Search ----------------
def is_noise_or_platform_domain(dom: str) -> bool:
    d = (dom or "").lower().strip()
    if not d or "." not in d:
        return True
    if is_platform(d):
        return True
    if any(d == nd or d.endswith("." + nd) for nd in NOISE_DOMAINS):
        return True
    if d.endswith((".gov", ".edu", ".mil", ".ac.uk", ".gov.uk", ".gov.cn", ".edu.cn")):
        return True
    return False


def resolve_market_info(country_input: str) -> dict:
    raw = (country_input or "").strip()
    key = raw.lower()
    if key in COUNTRY_MARKETS:
        return COUNTRY_MARKETS[key]
    for k, info in COUNTRY_MARKETS.items():
        if k in key or info["cn"] in raw:
            return info
    return {
        "country": raw or "Global",
        "cn": raw or "海外市场",
        "lang": "English",
        "terms": ["wholesaler", "importer", "distributor", "B2B supplier"],
    }


def build_localized_queries(product: str, country_input: str, buyer_types: str = "") -> list[str]:
    mkt = resolve_market_info(country_input)
    prod = re.sub(r"[，,；;。]+", " ", (product or "").strip()).split("  ")[0][:60].strip()
    queries = []
    for term in mkt["terms"][:3]:
        queries.append(f"{prod} {term} {mkt['country']}".strip())
    if buyer_types:
        bt = re.split(r"[,，/、;；]", buyer_types)[0].strip()
        if bt and all(bt.lower() not in q.lower() for q in queries):
            queries.append(f"{prod} {bt} {mkt['country']}".strip())
    return queries[:4]


def _unwrap_search_redirect(href: str) -> str:
    h = html.unescape((href or "").strip())
    if h.startswith("//"):
        h = "https:" + h
    if "uddg=" in h:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(h).query)
        if qs.get("uddg"):
            return qs["uddg"][0]
    return h


def _search_bing_html(query: str, max_results: int = 12, timeout: float = 10.0) -> tuple[list[dict], str]:
    """Query public Bing HTML results; stop immediately if gated by CAPTCHA / bot challenge."""
    url = "https://www.bing.com/search?" + urllib.parse.urlencode({"q": query, "count": str(min(30, max_results * 2))})
    req = urllib.request.Request(url, headers={
        "User-Agent": enrich_mod.UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(350_000).decode("utf-8", errors="replace")
    except Exception as e:
        return [], f"Bing 检索连接受限: {type(e).__name__}"

    if BOT_CHALLENGE_PATTERNS.search(raw[:15000]) and "b_algo" not in raw:
        return [], "Bing 返回人机验证页面，已按安全规范停止该搜索源（不绕过验证码）"

    out: list[dict] = []
    seen_doms: set[str] = set()
    for block in re.findall(r'<li[^>]*class="[^"]*b_algo[^"]*"[^>]*>([\s\S]*?)</li>', raw, re.I):
        m = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>([\s\S]*?)</a>', block, re.I)
        if not m:
            continue
        href = _unwrap_search_redirect(m.group(1))
        if not href.startswith(("http://", "https://")):
            continue
        dom = domain_of(href)
        if is_noise_or_platform_domain(dom) or dom in seen_doms:
            continue
        seen_doms.add(dom)
        title = re.sub(r"<[^>]+>", " ", html.unescape(m.group(2))).strip()
        title = re.sub(r"\s+", " ", title)
        company = re.split(r"\s+[|\-–—:]\s+", title)[0].strip()[:80] or dom
        pm = re.search(r"<p[^>]*>([\s\S]*?)</p>", block, re.I)
        snippet = re.sub(r"<[^>]+>", " ", html.unescape(pm.group(1))).strip() if pm else ""
        snippet = re.sub(r"\s+", " ", snippet)[:220]
        out.append({
            "company": company,
            "website": f"https://{dom}",
            "description": snippet,
            "source": "web_search",
            "source_url": href,
        })
        if len(out) >= max_results:
            break
    return out, ""


def _search_ddg_html(query: str, max_results: int = 12, timeout: float = 10.0) -> tuple[list[dict], str]:
    """Query public DuckDuckGo HTML results; stop immediately if gated by CAPTCHA / anomaly challenge."""
    data = urllib.parse.urlencode({"q": query}).encode("utf-8")
    req = urllib.request.Request("https://html.duckduckgo.com/html/", data=data, headers={
        "User-Agent": enrich_mod.UA,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "text/html,application/xhtml+xml",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status in (202, 403, 429):
                return [], f"DuckDuckGo 返回限流/验证状态 ({resp.status})，已按安全规范停止该渠道"
            raw = resp.read(350_000).decode("utf-8", errors="replace")
    except Exception as e:
        return [], f"DuckDuckGo 连接受限: {type(e).__name__}"

    if "anomaly-modal" in raw or (BOT_CHALLENGE_PATTERNS.search(raw[:15000]) and "result__a" not in raw):
        return [], "DuckDuckGo 返回人机验证挑战，已按安全规范停止该搜索源（不绕过验证码）"

    out: list[dict] = []
    seen_doms: set[str] = set()
    for m in re.finditer(r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>([\s\S]*?)</a>', raw, re.I):
        href = _unwrap_search_redirect(m.group(1))
        if not href.startswith(("http://", "https://")):
            continue
        dom = domain_of(href)
        if is_noise_or_platform_domain(dom) or dom in seen_doms:
            continue
        seen_doms.add(dom)
        title = re.sub(r"<[^>]+>", " ", html.unescape(m.group(2))).strip()
        title = re.sub(r"\s+", " ", title)
        company = re.split(r"\s+[|\-–—:]\s+", title)[0].strip()[:80] or dom
        out.append({
            "company": company,
            "website": f"https://{dom}",
            "description": title[:200],
            "source": "web_search",
            "source_url": href,
        })
        if len(out) >= max_results:
            break
    return out, ""


def public_web_search_buyers(queries: list[str], max_leads: int = 15, log_fn: Callable[[str], None] | None = None) -> list[dict]:
    if WEB_SEARCH_HOOK is not None:
        combined: list[dict] = []
        seen: set[str] = set()
        for q in queries:
            for item in WEB_SEARCH_HOOK(q, max_leads):
                dom = domain_of(item.get("website", ""))
                if dom and dom not in seen and not is_noise_or_platform_domain(dom):
                    seen.add(dom)
                    combined.append(item)
                    if len(combined) >= max_leads:
                        return combined
        return combined

    collected: list[dict] = []
    seen_doms: set[str] = set()
    ddg_blocked = False
    bing_blocked = False

    for q in queries:
        if len(collected) >= max_leads:
            break
        if not bing_blocked:
            items, warn = _search_bing_html(q, max_results=max_leads)
            if warn:
                bing_blocked = True
                if log_fn:
                    log_fn(f"ℹ️ {warn}")
            for it in items:
                dom = domain_of(it["website"])
                if dom and dom not in seen_doms:
                    seen_doms.add(dom)
                    collected.append(it)
        if len(collected) < max_leads and not ddg_blocked:
            items, warn = _search_ddg_html(q, max_results=max_leads)
            if warn:
                ddg_blocked = True
                if log_fn:
                    log_fn(f"ℹ️ {warn}")
            for it in items:
                dom = domain_of(it["website"])
                if dom and dom not in seen_doms:
                    seen_doms.add(dom)
                    collected.append(it)
    return collected[:max_leads]


# ---------------- Profile Initialization & Non-Destructive Preservation ----------------
def _fill_template_blank_fields(template_text: str, params: dict) -> str:
    """Fill ONLY blank placeholder lines in profile.md; never overwrite user-entered content."""
    product = str(params.get("product") or "").strip()
    country = str(params.get("country") or "").strip()
    buyer_types = str(params.get("buyer_types") or "").strip()
    exclude_types = str(params.get("exclude_types") or "").strip()
    sender_info = str(params.get("sender_info") or "").strip()
    mkt_str = ""
    if country:
        mkt = resolve_market_info(country)
        mkt_str = f"{mkt['country']}（{mkt['cn']}）" if mkt["country"] != mkt["cn"] else mkt["country"]

    fill_rules = [
        (re.compile(r"^(\s*-\s*(?:Name\s*/\s*category|主营产品)\s*[：:])\s*$", re.I), product),
        (re.compile(r"^(\s*-\s*(?:Countries\s*/\s*cities[^:：]*|目标国家/地区)\s*[：:])\s*$", re.I), mkt_str),
        (re.compile(r"^(\s*-\s*(?:Buyer types to target[^:：]*|目标买家类型)\s*[：:])\s*$", re.I), buyer_types),
        (re.compile(r"^(\s*-\s*(?:Buyer types to exclude[^:：]*|排除类型)\s*[：:])\s*$", re.I), exclude_types),
        (re.compile(r"^(\s*-\s*(?:Name\s*&\s*title|发件人及企业署名)\s*[：:])\s*$", re.I), sender_info),
    ]
    out_lines = []
    for line in template_text.splitlines():
        replaced = False
        for rx, val in fill_rules:
            if val:
                m = rx.match(line)
                if m:
                    out_lines.append(f"{m.group(1)} {val}")
                    replaced = True
                    break
        if not replaced:
            out_lines.append(line)
    return "\n".join(out_lines) + "\n"


def init_profile_if_missing(c: Campaign, params: dict | None = None) -> str:
    """Initialize profile.md ONLY when a campaign is newly created and has no profile.md yet."""
    if c.profile.exists():
        return c.profile.read_text(encoding="utf-8")
    c.ensure()
    tpl_path = SKILL_DIR / "templates" / "profile.md"
    base_txt = tpl_path.read_text(encoding="utf-8") if tpl_path.exists() else (
        "# Campaign profile · 获客项目画像\n\n## Product\n- Name / category:\n- MOQ:\n\n"
        "## Selling points (only true, verifiable claims)\n- Certifications:\n\n"
        "## Target market\n- Countries / cities (priority order):\n"
        "- Buyer types to target:\n- Buyer types to exclude:\n\n"
        "## Sender\n- Name & title:\n- Company:\n"
    )
    if params:
        p_defaults = dict(params)
        p_defaults.setdefault("buyer_types", "进口商、批发商、区域分销商 (importer / wholesaler / distributor)")
        p_defaults.setdefault("exclude_types", "同行生产制造工厂、纯C端零售个人店")
        content = _fill_template_blank_fields(base_txt, p_defaults)
    else:
        content = base_txt
    c.profile.write_text(content, encoding="utf-8")
    return content


def sync_profile_from_inputs(c: Campaign, params: dict, only_if_missing: bool = False) -> str:
    """Non-destructive profile helper: initializes if missing; never overwrites non-blank user fields."""
    if not c.profile.exists():
        return init_profile_if_missing(c, params)
    existing = c.profile.read_text(encoding="utf-8")
    if only_if_missing:
        return existing
    updated = _fill_template_blank_fields(existing, params)
    if updated != existing:
        c.ensure()
        c.profile.write_text(updated, encoding="utf-8")
    return updated


def parse_profile_defaults(profile_text: str) -> dict:
    """Extract product & country hints from existing profile.md to pre-fill the UI form."""
    prod = ""
    country = ""
    txt = profile_text or ""
    for pat in (
        r"主营产品[：:]\s*(.+)",
        r"Name\s*/\s*category[：:]\s*(.+)",
    ):
        m_p = re.search(pat, txt, re.I)
        if m_p and m_p.group(1).strip():
            prod = m_p.group(1).strip()
            break
    if not prod and txt:
        for line in txt.splitlines():
            if line.startswith("# ") and "模板" not in line and "Campaign profile" not in line and "Project" not in line:
                cand = line.lstrip("# ").split("：")[-1].strip()
                if cand and cand != "获客项目画像":
                    prod = cand
                    break
    for pat in (
        r"目标国家/地区[：:]\s*([^\n（(]+)",
        r"Countries\s*/\s*cities[^:：\n]*[：:]\s*([^\n（(]+)",
    ):
        m_c = re.search(pat, txt, re.I)
        if m_c and m_c.group(1).strip():
            country = m_c.group(1).strip()
            break
    return {"product": prod, "country": country}


# ---------------- Task Context & Background Task Manager ----------------
class TaskContext:
    def __init__(self, task_rec: dict, write_lock: threading.Lock, cancel_event: threading.Event):
        self.rec = task_rec
        self.write_lock = write_lock
        self.cancel_event = cancel_event

    def check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise InterruptedError("任务已被用户手动停止")

    def log(self, msg: str, progress: int | None = None, step: str | None = None) -> None:
        ts = _dt.datetime.now().strftime("%H:%M:%S")
        self.rec["logs"].append(f"[{ts}] {msg}")
        if len(self.rec["logs"]) > 200:
            self.rec["logs"] = self.rec["logs"][-200:]
        if progress is not None:
            self.rec["progress"] = max(0, min(100, int(progress)))
        if step is not None:
            self.rec["step"] = step


# ---------------- 5 Core Workflows ----------------
def run_find_leads(c: Campaign, params: dict, ctx: TaskContext) -> dict:
    if (c.dir / DEMO_MARKER).exists():
        raise RuntimeError("当前为虚构示例项目（仅供预览）。请先点击左上角“+ 新建项目”创建正式获客项目后再搜寻真实客户。")

    product = str(params.get("product") or "").strip()
    country_raw = str(params.get("country") or "").strip()
    if not product:
        defaults = parse_profile_defaults(c.profile.read_text(encoding="utf-8") if c.profile.exists() else "")
        product = defaults["product"]
        country_raw = country_raw or defaults["country"]
    if not product:
        raise ValueError("请先填写“产品名称与规格卖点”（例如：商用 UGR<19 LED 面板灯）")
    if not country_raw:
        raise ValueError("请先填写或选择“目标国家/市场”（例如：Germany 或 德国）")

    max_leads = max(1, min(50, int(params.get("max_leads") or 15)))
    buyer_types = str(params.get("buyer_types") or "进口商、批发商、分销商").strip()
    use_maps = bool(params.get("use_maps", False))
    mkt = resolve_market_info(country_raw)

    ctx.check_cancel()
    with ctx.write_lock:
        profile_txt = c.profile.read_text(encoding="utf-8") if c.profile.exists() else ""
        existing_doms = {r.get("domain") or domain_of(r.get("website", "")) for r in c.load()}
    ctx.log(f"📝 本轮搜客目标：{product} → {mkt['cn']} ({mkt['country']})", progress=8, step="生成多语种买家搜索词")

    queries = build_localized_queries(product, country_raw, buyer_types)
    eng = resolve_active_engine()
    candidates: list[dict] = []
    seen_cand_doms: set[str] = set(d for d in existing_doms if d)

    # 1) Optional AI query expansion + AI web search discovery
    if eng.get("configured"):
        ctx.check_cancel()
        if eng["web_capable"]:
            ctx.log(f"🤖 正在调用 {eng['label']} 联网检索 {mkt['cn']} 真实进口商与批发商...", progress=18, step="AI 联网搜索海外买家")
            ai_prompt = (
                f"Search the web for up to {max_leads} REAL B2B buyers ({buyer_types}) of '{product}' in {mkt['country']}.\n"
                f"Profile:\n{profile_txt}\n\n"
                f"STRICT RULES:\n"
                f"1. NEVER invent or guess companies or URLs. Every company and website MUST come from real web results.\n"
                f"2. Exclude marketplaces/directories (Alibaba, Amazon, Europages, Thomasnet, Wikipedia, social media).\n"
                f"3. Exclude domestic export competitors; focus on local importers, wholesalers, distributors, trade buyers in {mkt['country']}.\n"
                f"4. Output ONLY a JSON object: {{\"queries\": [\"...\"], \"buyers\": [{{\"company\": \"...\", \"website\": \"https://...\", "
                f"\"city\": \"...\", \"category\": \"wholesaler/importer/...\", \"description\": \"...\", \"source_url\": \"https://...\"}}]}}"
            )
            try:
                ai_res = call_ai_json(ai_prompt, allow_web_search=True, timeout=180)
                if isinstance(ai_res, dict):
                    for q in (ai_res.get("queries") or [])[:3]:
                        if isinstance(q, str) and q.strip() and q.strip() not in queries:
                            queries.insert(0, q.strip())
                    for b in (ai_res.get("buyers") or []):
                        if not isinstance(b, dict) or not b.get("website"):
                            continue
                        dom = domain_of(b["website"])
                        if not dom or dom in seen_cand_doms or is_noise_or_platform_domain(dom):
                            continue
                        seen_cand_doms.add(dom)
                        candidates.append({
                            "company": str(b.get("company") or dom).strip(),
                            "website": normalize_url(b["website"]),
                            "city": str(b.get("city") or "").strip(),
                            "category": str(b.get("category") or "").strip(),
                            "description": str(b.get("description") or "").strip()[:240],
                            "source": "web_search",
                            "source_url": str(b.get("source_url") or normalize_url(b["website"])).strip(),
                            "_needs_live_site_verify": True,
                        })
                ctx.log(f"✓ AI 联网检索返回 {len(candidates)} 家候选买家官网")
            except Exception as e:
                ctx.log(f"⚠️ AI 联网检索部分受限（将自动使用内置多语种检索继续）：{e}")
        else:
            # Non-web API model: ask it for localized search queries ONLY (never unverified company lists!)
            ctx.log(f"🌐 正在使用 {eng['label']} 生成 {mkt['lang']} 本地化买家检索词...", progress=15, step="生成本地语种检索词")
            q_prompt = (
                f"Generate 4 localized search engine queries in {mkt['lang']} and English to find real B2B importers, "
                f"wholesalers and distributors of '{product}' in {mkt['country']} ({buyer_types}).\n"
                f"Output ONLY JSON: {{\"queries\": [\"query1\", \"query2\", \"query3\", \"query4\"]}}"
            )
            try:
                q_res = call_ai_json(q_prompt, allow_web_search=False, timeout=45)
                if isinstance(q_res, dict):
                    ai_qs = [str(x).strip() for x in (q_res.get("queries") or []) if str(x).strip()]
                    if ai_qs:
                        queries = ai_qs[:4] + [q for q in queries if q not in ai_qs][:2]
            except Exception as e:
                ctx.log(f"ℹ️ 使用内置多语种词库（AI 扩词跳过：{e}）")

    # 2) Built-in public web buyer search
    ctx.check_cancel()
    if len(candidates) < max_leads:
        need = max_leads - len(candidates)
        ctx.log(f"🔎 正在执行多语种公开网页检索（关键词：{' / '.join(queries[:3])}）...", progress=32, step="多语种网页搜索候选企业")
        pub_items = public_web_search_buyers(queries[:4], max_leads=need + 6, log_fn=ctx.log)
        added_pub = 0
        for it in pub_items:
            dom = domain_of(it.get("website", ""))
            if not dom or dom in seen_cand_doms or is_noise_or_platform_domain(dom):
                continue
            seen_cand_doms.add(dom)
            candidates.append(it)
            added_pub += 1
            if len(candidates) >= max_leads:
                break
        ctx.log(f"✓ 公开网页检索新增 {added_pub} 家独立企业域名")

    # 3) Optional Google Maps scraping
    if use_maps and len(candidates) < max_leads:
        ctx.check_cancel()
        try:
            import maps_scraper as maps_mod
            map_q = f"{product} wholesaler in {mkt['country']}"
            ctx.log(f"🗺️ 正在启动 Google 地图商家采集：{map_q} ...", progress=45, step="Google 地图采集商家")
            map_items = maps_mod.scrape(map_q, max_results=max(5, max_leads - len(candidates)), headless=True)
            m_added = 0
            for m_it in map_items:
                dom = domain_of(m_it.get("website", ""))
                if dom and (dom in seen_cand_doms or is_noise_or_platform_domain(dom)):
                    continue
                if dom:
                    seen_cand_doms.add(dom)
                m_it["country"] = m_it.get("country") or mkt["country"]
                candidates.append(m_it)
                m_added += 1
                if len(candidates) >= max_leads:
                    break
            ctx.log(f"✓ Google 地图采集新增 {m_added} 家商家")
        except Exception as e:
            ctx.log(f"ℹ️ 已跳过 Google 地图采集：{e}")

    if not candidates:
        ctx.log("⚠️ 本轮未检索到新的独立企业官网（可能关键词过窄或公开搜索引擎触发限流）。建议简化产品关键词或开启 AI 联网 CLI / Gemini 搜索后重试。", progress=100, step="未找到新候选官网")
        return {"found_candidates": 0, "saved_leads": 0, "with_email": 0, "mx_valid": 0}

    # 4) Live Website Crawl & Contact Extraction (enrich_one) — also filters out unreachable hallucinated URLs!
    ctx.check_cancel()
    ctx.log(f"🕸️ 正在并发访问 {len(candidates)} 家候选官网首页及 Contact / Impressum 页提取邮箱电话...", progress=55, step="爬取企业官网提取邮箱与快照")
    c.pages.mkdir(parents=True, exist_ok=True)
    verified_records: list[tuple[dict, str]] = []
    discarded_unreachable = 0

    def _crawl_cand(cand: dict):
        if not cand.get("website"):
            return cand, {}, "", ""
        upd, snap, err = enrich_mod.enrich_one(cand, max_pages=5, timeout=10, max_chars=10000)
        return cand, upd, snap, err

    with ThreadPoolExecutor(max_workers=min(6, len(candidates))) as pool:
        futs = [pool.submit(_crawl_cand, cand) for cand in candidates[:max_leads]]
        done_n = 0
        for fut in as_completed(futs):
            ctx.check_cancel()
            done_n += 1
            cand, upd, snap, err = fut.result()
            need_verify = bool(cand.pop("_needs_live_site_verify", False))
            if err and not snap:
                if need_verify:
                    discarded_unreachable += 1
                    ctx.log(f"  ✗ 跳过无法访问的未证实域名 {cand.get('website')}: {err[:70]}")
                    continue
                cand["status"] = "error"
                cand["notes"] = f"官网访问受限: {err[:100]}"
                verified_records.append((cand, ""))
            else:
                for k, v in upd.items():
                    if v:
                        cand[k] = v
                cand["status"] = "enriched"
                verified_records.append((cand, snap))
            pct = 55 + int(28 * done_n / max(1, len(futs)))
            ctx.log(
                f"  [{done_n}/{len(futs)}] {cand.get('company')}: "
                + (f"提取邮箱 {cand.get('emails')}" if cand.get("emails") else ("已保存官网快照（暂未公开邮箱）" if snap else "连接受限")),
                progress=pct,
            )

    # Save verified leads into leads.csv + write page snapshots
    saved_ids: list[str] = []
    with ctx.write_lock:
        rows = c.load()
        for cand, snap in verified_records:
            cand.setdefault("country", mkt["country"])
            lid, res = upsert(rows, cand, overwrite=False, campaign=c)
            if res in ("added", "merged"):
                saved_ids.append(lid)
            if snap:
                (c.pages / f"{lid}.txt").write_text(snap, encoding="utf-8")
        c.save(rows)
        if saved_ids:
            sync_profile_from_inputs(c, params)

    # 5) Independent Email Domain DNS MX Check
    ctx.check_cancel()
    ctx.log("🛡️ 正在独立检测新提取邮箱的语法、一次性域名与收件服务器 DNS MX 配置...", progress=88, step="检测邮箱域名 DNS MX 配置")
    mx_summary = {"valid_leads": 0}
    if saved_ids:
        with ctx.write_lock:
            mx_summary = verify_mod.verify_campaign(
                c, workers=6, offline=False, prune_invalid=False,
                only_unverified=False, only_ids=saved_ids, timeout=5.0,
            )

    with ctx.write_lock:
        final_rows = [r for r in c.load() if r["id"] in set(saved_ids)]
    with_email = sum(1 for r in final_rows if r.get("emails"))
    mx_valid = sum(1 for r in final_rows if r.get("email_check") == "valid")
    ctx.log(
        f"🎉 搜客完成！入库 {len(saved_ids)} 家真实海外企业，其中 {with_email} 家提取到官网邮箱，{mx_valid} 家域名具备 MX 收信配置。"
        + (f"（已自动剔除 {discarded_unreachable} 个无法访问的未证实网址）" if discarded_unreachable else ""),
        progress=100, step="找客户与官网提取已完成",
    )
    return {
        "found_candidates": len(candidates),
        "saved_leads": len(saved_ids),
        "with_email": with_email,
        "mx_valid": mx_valid,
        "discarded_unreachable": discarded_unreachable,
    }


def run_score_leads(c: Campaign, params: dict, ctx: TaskContext) -> dict:
    eng = resolve_active_engine()
    if not eng.get("configured"):
        raise RuntimeError(eng["label"])

    only_ids = set(params.get("lead_ids") or [])
    rescore_all = bool(params.get("rescore_all", False))
    with ctx.write_lock:
        rows = c.load()
        profile_txt = c.profile.read_text(encoding="utf-8") if c.profile.exists() else ""

    targets = []
    for r in rows:
        if r.get("status") in ("unsubscribed", "bounced") or has_contact_hold(r):
            continue
        if only_ids:
            if r["id"] in only_ids:
                targets.append(r)
        elif rescore_all or not (r.get("grade") or "").strip():
            targets.append(r)

    if not targets:
        ctx.log("ℹ️ 当前没有待分析打分的客户（所有可联系客户均已打分，或可勾选重评）。", progress=100, step="无需重复打分")
        return {"scored": 0, "grade_a": 0, "grade_b": 0, "skipped_competitors": 0}

    # Ensure page snapshots exist for targets with websites
    missing_snaps = [r for r in targets if r.get("website") and not (c.pages / f"{r['id']}.txt").exists()]
    if missing_snaps:
        ctx.check_cancel()
        ctx.log(f"🌐 先为 {len(missing_snaps)} 家尚未抓取官网的客户补全网页快照与联系方式...", progress=12, step="补全客户官网快照")
        c.pages.mkdir(parents=True, exist_ok=True)
        for idx, r in enumerate(missing_snaps, start=1):
            ctx.check_cancel()
            upd, snap, err = enrich_mod.enrich_one(r, max_pages=4, timeout=10, max_chars=9000)
            if snap:
                with ctx.write_lock:
                    all_rows = c.load()
                    cur = next((x for x in all_rows if x["id"] == r["id"]), None)
                    if cur:
                        for k, v in upd.items():
                            if v and not cur.get(k):
                                cur[k] = v
                        if cur["status"] == "new":
                            cur["status"] = "enriched"
                        cur["updated_at"] = now()
                        (c.pages / f"{cur['id']}.txt").write_text(snap, encoding="utf-8")
                        c.save(all_rows)
                        r.update(cur)

    batch_size = 5
    scored_count = grade_a = grade_b = skipped_comp = 0
    total = len(targets)
    for start in range(0, total, batch_size):
        ctx.check_cancel()
        batch = targets[start: start + batch_size]
        pct = 20 + int(75 * start / max(1, total))
        ctx.log(f"🧠 正在调用 {eng['label']} 进行五维证据化打分（第 {start + 1}–{start + len(batch)} / {total} 家）...",
                progress=pct, step=f"AI 正在分析第 {start + 1}-{start + len(batch)} 家客户")

        items_payload = []
        for r in batch:
            snap_p = c.pages / f"{r['id']}.txt"
            snap_txt = snap_p.read_text(encoding="utf-8", errors="replace")[:2200] if snap_p.exists() else ""
            items_payload.append({
                "id": r["id"],
                "company": r.get("company", ""),
                "website": r.get("website", ""),
                "country": r.get("country", ""),
                "category": r.get("category", ""),
                "description": r.get("description", ""),
                "emails": r.get("emails", ""),
                "website_snapshot": snap_txt or "(无官网快照，请依据现有公开信息保守评估并注明待核实)",
            })

        prompt = (
            "你是资深外贸客户背调专家。请根据【我方项目画像】和每家海外企业的【官网快照】，按五维 100 分制逐一证据化评估：\n"
            "1. 产品匹配度 (0-30分)  2. 买家类型匹配 (0-25分：进口商/批发商/分销商高分；同行生产制造工厂或无关行业直接低分排除)\n"
            "3. 进口与B2B信号 (0-15分)  4. 规模与活跃度 (0-15分)  5. 可触达性 (0-15分：有企业邮箱加分)\n"
            "分级标准：A级(75-100)、B级(55-74)、C级(35-54)、D级(0-34，不合适/同行工厂)。\n"
            "严禁编造官网未提及的事实！若信息不足请在 score_reason 中如实注明。\n\n"
            f"【我方项目画像】\n{profile_txt or '外贸 B2B 出口项目（重点寻找海外进口商、批发商、分销商）'}\n\n"
            f"【待评估客户列表】\n{json.dumps(items_payload, ensure_ascii=False, indent=2)}\n\n"
            "请仅输出如下 JSON 对象：\n"
            '{"results": [{"id": "客户id", "score": 82, "grade": "A", "category": "importer / wholesaler", '
            '"score_reason": "中文具体打分依据（引用官网业务与产品线细节）", '
            '"hook": "One specific English fact from their website for cold email opening (no generic praise)", '
            '"recommend_skip": false}]}'
        )
        res = call_ai_json(prompt, allow_web_search=False, timeout=180)
        res_list = res.get("results") if isinstance(res, dict) else (res if isinstance(res, list) else [])
        by_id = {str(x.get("id", "")).strip(): x for x in (res_list or []) if isinstance(x, dict)}

        with ctx.write_lock:
            all_rows = c.load()
            for r in all_rows:
                if r["id"] not in by_id:
                    continue
                if r.get("status") in ("unsubscribed", "bounced") or has_contact_hold(r):
                    continue
                ev = by_id[r["id"]]
                sc_c, sc_ok = normalize_score(str(ev.get("score", "")))
                gr_c, gr_ok = normalize_grade(str(ev.get("grade", "")))
                if sc_ok and sc_c:
                    r["score"] = sc_c
                if gr_ok and gr_c:
                    r["grade"] = gr_c
                elif sc_ok and sc_c:
                    num = float(sc_c)
                    r["grade"] = "A" if num >= 75 else ("B" if num >= 55 else ("C" if num >= 35 else "D"))
                if ev.get("category"):
                    r["category"] = str(ev["category"]).strip()[:60]
                if ev.get("score_reason"):
                    r["score_reason"] = str(ev["score_reason"]).strip()[:300]
                if ev.get("hook"):
                    r["hook"] = str(ev["hook"]).strip()[:240]

                is_skip = bool(ev.get("recommend_skip")) or r.get("grade") == "D"
                if is_skip and r.get("status") in ("new", "enriched", "scored"):
                    r["status"] = "skip"
                    skipped_comp += 1
                elif r.get("status") in ("new", "enriched"):
                    r["status"] = "scored"

                if r.get("grade") == "A":
                    grade_a += 1
                elif r.get("grade") == "B":
                    grade_b += 1
                r["updated_at"] = now()
                scored_count += 1
            c.save(all_rows)

    ctx.log(
        f"✅ AI 客户分析完成：共评估 {scored_count} 家（A级 {grade_a} 家、B级 {grade_b} 家、自动排除不匹配/同行 {skipped_comp} 家）。",
        progress=100, step="AI 客户评分分级已完成",
    )
    return {"scored": scored_count, "grade_a": grade_a, "grade_b": grade_b, "skipped_competitors": skipped_comp}


def _clean_single_line_paragraphs(body: str) -> str:
    """Join hard-wrapped lines inside paragraphs so mail clients render cleanly and pass lint."""
    raw_paras = re.split(r"\n\s*\n", (body or "").replace("\r\n", "\n").strip())
    cleaned = []
    for p in raw_paras:
        lines = [ln.strip() for ln in p.splitlines() if ln.strip()]
        if not lines:
            continue
        # Keep bullet lists or signature lines separate; join prose hard-wraps
        if all(ln.startswith(("-", "*", "•")) for ln in lines) or len(lines[-1]) < 35 and any(
            lines[0].lower().startswith(g) for g in ("best", "kind regards", "regards", "sincerely", "cheers", "thanks")
        ):
            cleaned.append("\n".join(lines))
        else:
            cleaned.append(" ".join(lines))
    return "\n\n".join(cleaned).strip() + "\n"


def run_generate_drafts(c: Campaign, params: dict, ctx: TaskContext) -> dict:
    eng = resolve_active_engine()
    if not eng.get("configured"):
        raise RuntimeError(eng["label"])

    only_ids = set(params.get("lead_ids") or [])
    grades_allowed = {g.strip().upper() for g in str(params.get("grades") or "A,B").split(",") if g.strip()}
    followup_num = max(0, min(3, int(params.get("followup") or 0)))
    overwrite_existing = bool(params.get("overwrite", False))
    max_drafts = max(1, min(50, int(params.get("max_drafts") or 20)))

    with ctx.write_lock:
        rows = c.load()
        supp = c.suppressed()
        replies_all = inbox_mod.load_replies(c)
        declined_emails = {
            (rep.get("from_email") or "").strip().lower()
            for rep in replies_all
            if rep.get("intent") in ("not_interested", "unsubscribe", "bounce") and rep.get("from_email")
        }
        declined_lids = {
            rep.get("lead_id")
            for rep in replies_all
            if rep.get("intent") in ("not_interested", "unsubscribe") and rep.get("lead_id")
        }
        profile_txt = c.profile.read_text(encoding="utf-8") if c.profile.exists() else ""
        existing_draft_leads = set()
        if c.drafts.exists() and not overwrite_existing:
            for p in c.drafts.glob("*.md"):
                meta, _ = send_mod.parse_draft(p)
                if not send_mod.is_reply_draft(meta) and int(meta.get("followup") or 0) == followup_num:
                    if meta.get("lead_id"):
                        existing_draft_leads.add(meta["lead_id"])

    eligible: list[tuple[dict, str]] = []
    for r in rows:
        st = normalize_status(r.get("status", ""))[0]
        if st in ("unsubscribed", "bounced", "skip", "replied", "meeting", "won"):
            continue
        if (r.get("reply_intent") or "").strip().lower() in ("not_interested", "unsubscribe", "bounce"):
            continue
        if r["id"] in declined_lids:
            continue
        if followup_num == 0 and st == "sent":
            continue
        if has_contact_hold(r):
            continue
        if only_ids:
            if r["id"] not in only_ids:
                continue
        else:
            if (r.get("grade") or "").upper() not in grades_allowed and any(x.get("grade") for x in rows):
                continue
            if r["id"] in existing_draft_leads:
                continue
        addrs = parse_email_tokens(r.get("emails", ""), allow_domains=False)[0]
        active = [
            e for e in addrs
            if not is_suppressed(e, supp)
            and e.lower() not in declined_emails
            and verify_mod.check_syntax_and_policy(e)["status"] != "invalid"
        ]
        if not active:
            continue
        eligible.append((r, active[0]))
        if len(eligible) >= max_drafts:
            break

    if not eligible:
        ctx.log("ℹ️ 当前没有符合条件且尚未建稿的可联系客户（请先执行“AI 分析客户”或检查客户是否已有草稿/缺可用邮箱）。",
                progress=100, step="没有待生成草稿的客户")
        return {"created": 0, "lint_clean": 0, "with_warnings": 0}

    created = lint_clean = with_warnings = 0
    batch_size = 4
    total = len(eligible)

    for start in range(0, total, batch_size):
        ctx.check_cancel()
        batch = eligible[start: start + batch_size]
        pct = 15 + int(75 * start / max(1, total))
        ctx.log(f"✍️ 正在调用 {eng['label']} 撰写个性化英文开发信（第 {start + 1}–{start + len(batch)} / {total} 封）...",
                progress=pct, step=f"AI 正在撰写第 {start + 1}-{start + len(batch)} 封开发信")

        payload = []
        for r, rcpt in batch:
            snap_p = c.pages / f"{r['id']}.txt"
            snap_excerpt = snap_p.read_text(encoding="utf-8", errors="replace")[:1200] if snap_p.exists() else ""
            payload.append({
                "id": r["id"],
                "to": rcpt,
                "company": r.get("company", ""),
                "country": r.get("country", ""),
                "category": r.get("category", ""),
                "contact_name": r.get("contact_name", ""),
                "hook": r.get("hook", ""),
                "score_reason": r.get("score_reason", ""),
                "followup": followup_num,
                "website_excerpt": snap_excerpt,
            })

        mode_desc = (
            f"跟进邮件 (Follow-up #{followup_num}，简短礼貌提醒上一封邮件，45-80词)"
            if followup_num > 0 else
            "首封一对一外贸开发信 (65-110词，首句自然引用对方官网业务细节 hook)"
        )
        prompt = (
            f"你是顶尖外贸 B2B 开发信撰稿人。请根据【我方项目画像】为以下海外买家分别撰写{mode_desc}。\n"
            "严格合规要求：\n"
            "1. 默认使用地道简洁的商务英语（若目标国为德国/法国/西班牙也可在称呼上体现礼貌，正文保持清晰英文）。\n"
            "2. 严禁留下任何未填充占位符（绝对禁止出现 {name}、[Your Name]、[Company] 等括号占位符！若画像未提供发件人姓名，结尾署名为 Export Sales Team）。\n"
            "3. 严禁使用垃圾邮件高危词（如 FREE, 100%, guarantee, best price, cheapest, act now, click here, !!, $$）。\n"
            "4. 每一自然段必须写成连续的一整行，段落之间用空行分隔，不要在句子中间硬换行。\n"
            "5. 只使用【我方项目画像】中的真实产品与规格，绝不虚构认证或客户案例；结尾用低门槛问题收尾（如询问是否需要规格书/报价单）。\n\n"
            f"【我方项目画像】\n{profile_txt or 'Commercial B2B manufacturer & exporter'}\n\n"
            f"【目标买家列表】\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n\n"
            "请仅输出如下 JSON 对象：\n"
            '{"drafts": [{"id": "客户id", "subject": "具体不夸张的邮件主题", "body": "完整邮件正文"}]}'
        )
        res = call_ai_json(prompt, allow_web_search=False, timeout=180)
        d_list = res.get("drafts") if isinstance(res, dict) else (res if isinstance(res, list) else [])
        by_id = {str(x.get("id", "")).strip(): x for x in (d_list or []) if isinstance(x, dict)}

        with ctx.write_lock:
            c.ensure()
            all_rows = c.load()
            leads_map = {x["id"]: x for x in all_rows}
            log_rows = send_mod.read_log(c)
            supp_now = c.suppressed()
            ver_map = send_mod.load_verified_map(c)
            rep_map = send_mod.load_replies_map(c)

            for r, rcpt in batch:
                gen = by_id.get(r["id"])
                if not gen or not gen.get("subject") or not gen.get("body"):
                    continue
                if is_suppressed(rcpt, supp_now):
                    continue
                subj = re.sub(r"[\r\n]+", " ", str(gen["subject"]).strip())[:140]
                # Strip accidental template placeholders if any model slipped
                subj = re.sub(r"\[(?:your name|company|name)\]|\{[A-Za-z_ ]+\}", "", subj, flags=re.I).strip()
                body_clean = _clean_single_line_paragraphs(str(gen["body"]))
                body_clean = re.sub(r"\[(?:your name|your company)\]", "Export Sales Team", body_clean, flags=re.I)

                suffix = f"_followup{followup_num}" if followup_num > 0 else ""
                fname = slug(r["id"]) + suffix + ".md"
                dpath = c.drafts / fname
                content = (
                    f"---\nto: {rcpt}\nlead_id: {r['id']}\nsubject: {subj}\nfollowup: {followup_num}\n---\n"
                    f"{body_clean}"
                )
                dpath.write_text(content, encoding="utf-8")
                meta, parsed_body = send_mod.parse_draft(dpath)
                errs, warns = send_mod.validate(
                    dpath, meta, parsed_body, leads_map, log_rows, supp_now, ver_map, rep_map,
                    is_demo=(c.dir / DEMO_MARKER).exists(),
                )
                created += 1
                if not errs and not warns:
                    lint_clean += 1
                else:
                    with_warnings += 1

                cur = leads_map.get(r["id"])
                if cur and followup_num == 0 and cur.get("status") in ("new", "enriched", "scored"):
                    cur["status"] = "drafted"
                    cur["updated_at"] = now()
            c.save(all_rows)

    ctx.log(
        f"✅ 开发信草稿生成完成：共生成 {created} 封（{lint_clean} 封零警告直接通过合规检查），请前往“开发信与回复草稿”审阅确认。",
        progress=100, step="开发信草稿已生成",
    )
    return {"created": created, "lint_clean": lint_clean, "with_warnings": with_warnings}


def run_analyze_replies(c: Campaign, params: dict, ctx: TaskContext) -> dict:
    eng = resolve_active_engine()
    if not eng.get("configured"):
        raise RuntimeError(eng["label"])

    sync_imap = bool(params.get("sync_imap", False))
    auto_draft_reply = bool(params.get("auto_draft_reply", True))
    is_demo = (c.dir / DEMO_MARKER).exists()

    fetched_count = 0
    if sync_imap and not is_demo:
        ctx.check_cancel()
        cfg = inbox_mod.load_imap_config(c)
        if cfg.get("host") and cfg.get("user") and cfg.get("password") and "YOUR_" not in str(cfg.get("password")):
            ctx.log(f"📥 正在连接 IMAP 收件箱 ({cfg['host']}) 拉取最近 30 天客户回信...", progress=15, step="同步 IMAP 收件箱")
            raw_msgs = inbox_mod.fetch_imap_raw(cfg, days=30, max_msgs=150)
            with ctx.write_lock:
                st = inbox_mod.process_messages(c, raw_msgs, self_email=cfg.get("self_email", ""))
                fetched_count = st.get("matched", 0)
            ctx.log(f"✓ IMAP 同步完成：新匹配 {fetched_count} 封客户回信")

    with ctx.write_lock:
        replies = inbox_mod.load_replies(c)
        profile_txt = c.profile.read_text(encoding="utf-8") if c.profile.exists() else ""
        supp = c.suppressed()
        existing_reply_drafts = set()
        if c.drafts.exists():
            for p in c.drafts.glob("*.md"):
                meta, _ = send_mod.parse_draft(p)
                if send_mod.is_reply_draft(meta) and meta.get("reply_to_id"):
                    existing_reply_drafts.add(meta["reply_to_id"])

    only_rids = set(params.get("reply_ids") or [])
    targets = []
    for r in replies:
        if r.get("intent") in ("bounce", "unsubscribe"):
            continue  # Bounce and unsubscribe stay strictly locked!
        if only_rids:
            if r["reply_id"] in only_rids:
                targets.append(r)
        elif r.get("ai_reviewed") != "yes" or bool(params.get("reanalyze_all", False)):
            targets.append(r)

    if not targets:
        ctx.log("ℹ️ 当前收件箱没有待 AI 深度复核的客户回信。", progress=100, step="无待分析回信")
        return {"fetched": fetched_count, "analyzed": 0, "reply_drafts_created": 0}

    analyzed = reply_drafts = 0
    for idx, r in enumerate(targets, start=1):
        ctx.check_cancel()
        pct = 25 + int(70 * (idx - 1) / max(1, len(targets)))
        ctx.log(f"📬 正在深度分析回信 [{idx}/{len(targets)}]：{r.get('company') or r.get('from_email')} ...",
                progress=pct, step=f"AI 分析第 {idx}/{len(targets)} 封客户回信")

        detail_p = c.replies_dir / f"{r['reply_id']}.json"
        clean_body = r.get("snippet", "")
        if detail_p.exists():
            try:
                d = json.loads(detail_p.read_text(encoding="utf-8"))
                clean_body = d.get("clean_body") or d.get("body") or clean_body
            except Exception:
                pass

        prompt = (
            "你是资深外贸业务总监。请阅读海外买家的回信原文，判断真实采购意向，提炼中文要点摘要，并在需要回复时起草专业英文回复：\n"
            "允许的 intent 值：interested（明确询价/要目录/要样品/约谈）、question（询问具体规格/认证/交期/MOQ问题）、"
            "referral（转交其他采购负责人）、out_of_office（休假自动回复）、not_interested（明确拒绝暂无需求）、"
            "unsubscribe（要求退订不再联系）。\n\n"
            f"【我方项目画像】\n{profile_txt or '外贸出口供应商'}\n\n"
            f"【客户回信信息】\n"
            f"- 客户公司: {r.get('company')}\n- 发件人: {r.get('from_name')} <{r.get('from_email')}>\n"
            f"- 主题: {r.get('subject')}\n- 回信正文:\n{clean_body[:3000]}\n\n"
            "请仅输出如下 JSON 对象（若无需回信，reply_body 留空字符串；严禁留 {占位符}）：\n"
            '{"intent": "interested", "summary": "中文一句话精准概括客户核心诉求与跟进建议（50字内）", '
            '"should_reply": true, "reply_subject": "Re: ...", "reply_body": "英文回复正文（分段单行，针对客户问题逐点回应）"}'
        )
        ev = call_ai_json(prompt, allow_web_search=False, timeout=120)
        if not isinstance(ev, dict):
            continue
        new_intent = str(ev.get("intent") or r.get("intent") or "needs_review").strip().lower()
        if new_intent not in REPLY_INTENTS or not new_intent:
            new_intent = r.get("intent") or "needs_review"
        new_sum = str(ev.get("summary") or r.get("summary") or "").strip()[:180]

        with ctx.write_lock:
            inbox_mod.set_reply_intent(c, r["reply_id"], new_intent, summary=new_sum)
            analyzed += 1
            supp_now = c.suppressed()
            sender = (r.get("from_email") or "").strip().lower()
            if (
                auto_draft_reply
                and new_intent in ("interested", "question")
                and ev.get("should_reply")
                and ev.get("reply_body")
                and sender
                and not is_suppressed(sender, supp_now)
                and r["reply_id"] not in existing_reply_drafts
            ):
                c.ensure()
                r_subj = str(ev.get("reply_subject") or ("Re: " + (r.get("subject") or "Inquiry"))).strip()
                r_subj = re.sub(r"[\r\n]+", " ", r_subj)[:140]
                r_body = _clean_single_line_paragraphs(str(ev["reply_body"]))
                fname = f"reply_{slug(r['reply_id'])}.md"
                headers = [
                    "kind: reply",
                    f"to: {sender}",
                    f"lead_id: {r.get('lead_id', '')}",
                    f"subject: {r_subj}",
                    f"reply_to_id: {r['reply_id']}",
                ]
                if r.get("message_id"):
                    headers.append(f"in_reply_to: {r['message_id']}")
                (c.drafts / fname).write_text("---\n" + "\n".join(headers) + "\n---\n" + r_body, encoding="utf-8")
                existing_reply_drafts.add(r["reply_id"])
                reply_drafts += 1

    ctx.log(
        f"✅ 客户回信分析完成：深度复核 {analyzed} 封回信，并为高意向询盘自动起草了 {reply_drafts} 封独立人工回复草稿。",
        progress=100, step="客户回信分析已完成",
    )
    return {"fetched": fetched_count, "analyzed": analyzed, "reply_drafts_created": reply_drafts}


def build_daily_plan_data(c: Campaign) -> dict:
    """Deterministic CRM funnel analysis for Today's Follow-up Plan."""
    rows = c.load()
    supp = c.suppressed()
    replies = inbox_mod.load_replies(c)
    sent_log = send_mod.read_log(c)
    cfg = send_mod.load_config(c)
    today_str = today()
    today_date = _dt.date.fromisoformat(today_str)

    drafts_by_lead_cold: dict[str, list[dict]] = {}
    reply_draft_by_rid: dict[str, str] = {}
    if c.drafts.exists():
        leads_map = {r["id"]: r for r in rows}
        ver_map = send_mod.load_verified_map(c)
        rep_map = send_mod.load_replies_map(c)
        is_demo = (c.dir / DEMO_MARKER).exists()
        for p in sorted(c.drafts.glob("*.md")):
            meta, body = send_mod.parse_draft(p)
            errs, _ = send_mod.validate(p, meta, body, leads_map, sent_log, supp, ver_map, rep_map, is_demo=is_demo)
            if send_mod.is_reply_draft(meta):
                if meta.get("reply_to_id"):
                    reply_draft_by_rid[meta["reply_to_id"]] = p.name
            else:
                lid = meta.get("lead_id", "")
                drafts_by_lead_cold.setdefault(lid, []).append({
                    "name": p.name, "followup": int(meta.get("followup") or 0),
                    "valid": len(errs) == 0, "to": meta.get("to", ""),
                })

    sent_reply_rids = {
        (r.get("reply_to_id") or "").strip()
        for r in sent_log
        if r.get("followup") == "reply" and r.get("reply_to_id")
    }
    declined_emails = {
        (rep.get("from_email") or "").strip().lower()
        for rep in replies
        if rep.get("intent") in ("not_interested", "unsubscribe", "bounce") and rep.get("from_email")
    }
    declined_lids = {
        rep.get("lead_id")
        for rep in replies
        if rep.get("intent") in ("not_interested", "unsubscribe") and rep.get("lead_id")
    }

    # 1) Urgent buyer inquiries needing human reply (handled reply_ids exit "今日必回"; new reply_ids still alert!)
    urgent_replies = []
    for rep in replies:
        if rep.get("intent") not in ("interested", "question", "referral"):
            continue
        rid = rep.get("reply_id", "")
        if rep.get("reply_state") in ("sent", "sent_external") or (rid and rid in sent_reply_rids):
            continue
        sender = (rep.get("from_email") or "").strip().lower()
        if sender and is_suppressed(sender, supp):
            continue
        urgent_replies.append({
            "reply_id": rid,
            "lead_id": rep.get("lead_id", ""),
            "company": rep.get("company", ""),
            "from_email": rep.get("from_email", ""),
            "intent": rep.get("intent", ""),
            "received_at": rep.get("received_at", ""),
            "summary": rep.get("summary", ""),
            "draft_name": reply_draft_by_rid.get(rid, ""),
        })

    # 2) Due follow-ups (3+ days after initial cold email -> followup 1; 7+ days after followup 1 -> followup 2)
    sent_by_lead: dict[str, list[dict]] = {}
    for s in sent_log:
        if s.get("followup") == "reply":
            continue
        for k in filter(None, [s.get("lead_id", ""), (s.get("to") or "").strip().lower()]):
            sent_by_lead.setdefault(k, []).append(s)

    due_followups = []
    ready_first_touch = []
    needs_scoring = []
    needs_review = []

    for r in rows:
        st = normalize_status(r.get("status", ""))[0]
        hold = has_contact_hold(r)
        addrs = parse_email_tokens(r.get("emails", ""), allow_domains=False)[0]
        active_addrs = [e for e in addrs if not is_suppressed(e, supp) and e.lower() not in declined_emails]

        if hold:
            needs_review.append({
                "id": r["id"], "company": r.get("company", ""), "kind": "hold",
                "detail": hold, "grade": r.get("grade", ""),
            })
            continue
        if st in ("unsubscribed", "bounced", "skip", "won", "meeting", "replied"):
            continue
        if (r.get("reply_intent") or "").strip().lower() in ("not_interested", "unsubscribe", "bounce") or r["id"] in declined_lids:
            continue

        prev_sends = sent_by_lead.get(r["id"]) or []
        if not prev_sends:
            for addr in addrs:
                if sent_by_lead.get(addr.lower()):
                    prev_sends = sent_by_lead[addr.lower()]
                    break

        if st == "sent" and not prev_sends:
            needs_review.append({
                "id": r["id"], "company": r.get("company", ""), "kind": "sent_without_log",
                "detail": "客户状态已标记为“已发信”，但缺少本地发送日志记录，已转入待核实（不再推荐首封开发信）",
                "grade": r.get("grade", ""),
            })
            continue
        if prev_sends and active_addrs:
            last = prev_sends[-1]
            try:
                last_dt = _dt.date.fromisoformat((last.get("date") or "")[:10])
                days_ago = (today_date - last_dt).days
            except ValueError:
                days_ago = 0
            try:
                last_fu = int(last.get("followup") or 0)
            except ValueError:
                last_fu = 0
            next_fu = last_fu + 1
            threshold = 3 if next_fu == 1 else 7
            if next_fu <= 2 and days_ago >= threshold:
                existing_fu_draft = next(
                    (d["name"] for d in drafts_by_lead_cold.get(r["id"], []) if d["followup"] == next_fu), ""
                )
                due_followups.append({
                    "id": r["id"], "company": r.get("company", ""), "country": r.get("country", ""),
                    "to": active_addrs[0], "days_since_last": days_ago, "next_followup": next_fu,
                    "draft_name": existing_fu_draft, "grade": r.get("grade", ""),
                })
            continue

        # Not yet emailed
        gr = (r.get("grade") or "").upper()
        if not gr:
            needs_scoring.append({"id": r["id"], "company": r.get("company", ""), "has_email": bool(active_addrs)})
            continue

        if gr in ("A", "B"):
            if not active_addrs:
                needs_review.append({
                    "id": r["id"], "company": r.get("company", ""), "kind": "missing_email",
                    "detail": f"{gr}级高匹配客户但官网未公开邮箱，建议通过官网表单或 LinkedIn 联系",
                    "grade": gr,
                })
            else:
                d_list = drafts_by_lead_cold.get(r["id"], [])
                ready_first_touch.append({
                    "id": r["id"], "company": r.get("company", ""), "country": r.get("country", ""),
                    "grade": gr, "score": safe_score_float(r.get("score", ""), 0),
                    "to": active_addrs[0], "hook": r.get("hook", ""),
                    "draft_name": d_list[0]["name"] if d_list else "",
                })

    ready_first_touch.sort(key=lambda x: (0 if x["grade"] == "A" else 1, -x["score"]))
    sent_today = sum(1 for s in sent_log if s.get("date") == today_str)
    daily_cap = int(cfg.get("daily_cap", 30))
    quota_remaining = max(0, daily_cap - sent_today)

    return {
        "generated_at": now(),
        "date": today_str,
        "daily_cap": daily_cap,
        "sent_today": sent_today,
        "quota_remaining": quota_remaining,
        "urgent_replies": urgent_replies,
        "due_followups": due_followups,
        "ready_first_touch": ready_first_touch,
        "recommended_today_batch": ready_first_touch[:max(1, quota_remaining)] if quota_remaining > 0 else [],
        "needs_scoring_count": len(needs_scoring),
        "needs_review": needs_review,
        "ai_advice": "",
    }


def run_daily_plan(c: Campaign, params: dict, ctx: TaskContext) -> dict:
    ctx.log("📊 正在盘点客户漏斗、收件箱询盘、发送日志与每日安全发信配额...", progress=30, step="统计漏斗与到期跟进客户")
    with ctx.write_lock:
        plan = build_daily_plan_data(c)
        profile_txt = c.profile.read_text(encoding="utf-8") if c.profile.exists() else ""

    eng = resolve_active_engine()
    if eng.get("configured") and bool(params.get("with_ai_advice", True)):
        ctx.check_cancel()
        ctx.log(f"🤖 正在调用 {eng['label']} 生成今日外贸跟进优先级建议...", progress=70, step="生成 AI 今日行动建议")
        summary_for_ai = {
            "urgent_replies_count": len(plan["urgent_replies"]),
            "urgent_replies_samples": plan["urgent_replies"][:5],
            "due_followups_count": len(plan["due_followups"]),
            "ready_first_touch_count": len(plan["ready_first_touch"]),
            "drafted_ready_count": sum(1 for x in plan["ready_first_touch"] if x["draft_name"]),
            "undrafted_ab_count": sum(1 for x in plan["ready_first_touch"] if not x["draft_name"]),
            "needs_scoring_count": plan["needs_scoring_count"],
            "needs_review_count": len(plan["needs_review"]),
            "quota_remaining": plan["quota_remaining"],
        }
        prompt = (
            "你是务实的外贸销售主管。根据今日 CRM 盘点数据，用中文给出 3-4 条简明扼要、可直接执行的【今日跟进重点建议】（每条不超过45字，按商业成交价值从高到低排序）：\n"
            f"项目简况：{profile_txt[:400]}\n"
            f"今日盘点：{json.dumps(summary_for_ai, ensure_ascii=False)}\n"
            '请仅输出 JSON：{"advice": ["1. ...", "2. ...", "3. ..."]}'
        )
        try:
            res = call_ai_json(prompt, allow_web_search=False, timeout=60)
            if isinstance(res, dict) and isinstance(res.get("advice"), list):
                plan["ai_advice"] = "\n".join(str(x).strip() for x in res["advice"] if str(x).strip())
        except Exception as e:
            ctx.log(f"ℹ️ AI 策略润色已跳过（结构化跟进清单已完整生成）：{e}")

    if not plan["ai_advice"]:
        tips = []
        if plan["urgent_replies"]:
            tips.append(f"1. 优先处理 {len(plan['urgent_replies'])} 条客户高意向询盘/提问，黄金 4 小时内人工确认回复转化率最高。")
        if plan["due_followups"]:
            tips.append(f"2. 有 {len(plan['due_followups'])} 家已发信客户到达 3–7 天跟进窗口，建议今日生成简短跟进信二次触达。")
        undrafted = sum(1 for x in plan["ready_first_touch"] if not x["draft_name"])
        if undrafted:
            tips.append(f"3. 还有 {undrafted} 家 A/B 级优质买家尚未生成首封开发信，可点击“生成开发信”一键备齐草稿。")
        elif plan["recommended_today_batch"]:
            tips.append(f"3. 今日剩余安全发信额度 {plan['quota_remaining']} 封，建议优先预演并发送前 {len(plan['recommended_today_batch'])} 家 A/B 级买家。")
        if plan["needs_scoring_count"]:
            tips.append(f"4. 库内有 {plan['needs_scoring_count']} 家新线索待评级，点击“AI 分析客户”筛选高匹配买家。")
        if not tips:
            tips.append("1. 当前待办已清空！可在工作台输入新细分品类或新国家继续拓展海外买家。")
        plan["ai_advice"] = "\n".join(tips)

    with ctx.write_lock:
        c.ensure()
        (c.dir / "daily_plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        md_lines = [
            f"# 今日外贸跟进计划 ({plan['date']})",
            f"\n生成时间：{plan['generated_at']} ｜ 今日发信配额：已发 {plan['sent_today']} / 上限 {plan['daily_cap']}（剩余 {plan['quota_remaining']}）\n",
            "## 🎯 今日行动重点",
            plan["ai_advice"],
            f"\n## 🔥 今日必回询盘 ({len(plan['urgent_replies'])})",
        ]
        for x in plan["urgent_replies"]:
            md_lines.append(f"- **{x['company'] or x['lead_id']}** (`{x['from_email']}`) — {x['summary']}")
        md_lines.append(f"\n## 🔄 到期跟进客户 ({len(plan['due_followups'])})")
        for x in plan["due_followups"]:
            md_lines.append(f"- **{x['company'] or x['id']}** (`{x['to']}`) — 距上次发信 {x['days_since_last']} 天（建议第 {x['next_followup']} 次跟进）")
        md_lines.append(f"\n## ✉️ 今日推荐首封触达 ({len(plan['recommended_today_batch'])})")
        for x in plan["recommended_today_batch"]:
            md_lines.append(f"- [{x['grade']}级] **{x['company'] or x['id']}** (`{x['to']}`) — 草稿：{x['draft_name'] or '待生成'}")
        (c.dir / "daily_plan.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    ctx.log(
        f"✅ 今日跟进计划已生成：必回询盘 {len(plan['urgent_replies'])} 条、到期跟进 {len(plan['due_followups'])} 家、"
        f"今日首封推荐 {len(plan['recommended_today_batch'])} 家、待核实项 {len(plan['needs_review'])} 项。",
        progress=100, step="今日跟进计划已就绪",
    )
    return plan


def load_saved_daily_plan(c: Campaign) -> dict | None:
    p = c.dir / "daily_plan.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


ACTION_HANDLERS = {
    "find_leads": ("开始寻找客户", run_find_leads),
    "score_leads": ("AI 分析客户", run_score_leads),
    "generate_drafts": ("生成开发信", run_generate_drafts),
    "analyze_replies": ("分析客户回复", run_analyze_replies),
    "daily_plan": ("生成今日跟进计划", run_daily_plan),
}


class WorkbenchTaskManager:
    def __init__(self, write_lock: threading.Lock):
        self.write_lock = write_lock
        self._lock = threading.Lock()
        self._tasks: dict[str, dict] = {}
        self._cancels: dict[str, threading.Event] = {}
        self._seq = 0

    def start_task(self, campaign: Campaign, action: str, params: dict) -> dict:
        if action not in ACTION_HANDLERS:
            raise ValueError(f"未知工作台任务类型: {action}")
        title, fn = ACTION_HANDLERS[action]
        camp_key = str(campaign.dir.resolve())

        with self._lock:
            for existing in self._tasks.values():
                if existing["campaign_dir"] == camp_key and existing["status"] == "running":
                    raise RuntimeError(f"当前项目正在执行“{existing['title']}”（{existing['step']}），请等待完成或先点击停止")
            self._seq += 1
            tid = f"wb_{int(time.time())}_{self._seq}"
            cancel_ev = threading.Event()
            rec = {
                "task_id": tid,
                "action": action,
                "title": title,
                "campaign": campaign.dir.name,
                "campaign_dir": camp_key,
                "status": "running",
                "progress": 3,
                "step": f"正在准备 {title} ...",
                "logs": [f"[{_dt.datetime.now().strftime('%H:%M:%S')}] 🚀 已启动任务：{title}"],
                "result": None,
                "error": "",
                "started_at": now(),
                "finished_at": "",
            }
            self._tasks[tid] = rec
            self._cancels[tid] = cancel_ev

        ctx = TaskContext(rec, self.write_lock, cancel_ev)

        def _worker():
            try:
                res = fn(campaign, params, ctx)
                rec["result"] = res
                rec["status"] = "done"
                rec["progress"] = 100
                rec["finished_at"] = now()
            except InterruptedError as e:
                ctx.log(f"⏹️ {e}")
                rec["status"] = "cancelled"
                rec["error"] = str(e)
                rec["finished_at"] = now()
            except Exception as e:
                safe_err = sanitize_secrets(str(e))
                ctx.log(f"❌ 任务中断：{safe_err}")
                rec["status"] = "error"
                rec["error"] = safe_err
                rec["finished_at"] = now()

        threading.Thread(target=_worker, name=f"tlh-{tid}", daemon=True).start()
        return dict(rec)

    def cancel_task(self, task_id: str) -> dict:
        with self._lock:
            rec = self._tasks.get(task_id)
            ev = self._cancels.get(task_id)
        if not rec or not ev:
            raise KeyError(f"任务不存在: {task_id}")
        ev.set()
        return dict(rec)

    def list_tasks(self, campaign: Campaign | None = None, limit: int = 8) -> list[dict]:
        camp_key = str(campaign.dir.resolve()) if campaign is not None else ""
        with self._lock:
            items = list(self._tasks.values())
        if camp_key:
            items = [t for t in items if t["campaign_dir"] == camp_key]
        items.sort(key=lambda t: t["task_id"], reverse=True)
        return [dict(t, logs=list(t["logs"])) for t in items[:limit]]

    def get_task(self, task_id: str) -> dict:
        with self._lock:
            rec = self._tasks.get(task_id)
            if not rec:
                raise KeyError(f"任务不存在: {task_id}")
            return dict(rec, logs=list(rec["logs"]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="show detected AI CLI agents and API engine status")
    sub.add_parser("test", help="send a quick ping to the active AI engine")
    p_plan = sub.add_parser("daily-plan", help="generate today's follow-up plan for a campaign")
    p_plan.add_argument("campaign")
    p_plan.add_argument("--no-ai", action="store_true")
    a = ap.parse_args()

    if a.cmd == "status":
        print(json.dumps(get_engine_status(), ensure_ascii=False, indent=2))
    elif a.cmd == "test":
        print(json.dumps(test_ai_engine(), ensure_ascii=False, indent=2))
    elif a.cmd == "daily-plan":
        c = Campaign(a.campaign)
        c.require()
        rec = {"logs": [], "progress": 0, "step": ""}
        ctx = TaskContext(rec, threading.Lock(), threading.Event())
        plan = run_daily_plan(c, {"with_ai_advice": not a.no_ai}, ctx)
        print(json.dumps(plan, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
