from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import __version__, audio_library, exporter, library, service
from .config import APP_NAME, APP_VERSION, DEFAULT_PORT
from .utils import UserFacingError, clean_text, loads

LOG = logging.getLogger("mashcut")
MAX_JSON_BODY = 1024 * 1024
MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024
MAX_AUDIO_UPLOAD_BYTES = 512 * 1024 * 1024
CHUNK_SIZE = 512 * 1024


def _audio_content_type(path: Path) -> str:
    return {
        ".m4a": "audio/mp4",
        ".mp3": "audio/mpeg",
        ".aac": "audio/aac",
        ".wav": "audio/wav",
        ".flac": "audio/flac",
        ".ogg": "audio/ogg",
        ".opus": "audio/ogg",
        ".webm": "audio/webm",
        ".aiff": "audio/aiff",
        ".aif": "audio/aiff",
        ".wma": "audio/x-ms-wma",
    }.get(path.suffix.lower(), "application/octet-stream")


def _video_content_type(path: Path) -> str:
    return {
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".mov": "video/quicktime",
        ".webm": "video/webm",
        ".mkv": "video/x-matroska",
        ".avi": "video/x-msvideo",
    }.get(path.suffix.lower(), "application/octet-stream")


class MashCutServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], handler, ctx, token: str):
        self.ctx = ctx
        self.token = token
        super().__init__(address, handler)

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        LOG.exception("Unhandled server error for %s", client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MashCut/1.0"
    sys_version = ""

    # ---------- helpers ----------
    @property
    def ctx(self):
        return self.server.ctx  # type: ignore[attr-defined]

    @property
    def token(self) -> str:
        return self.server.token  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        LOG.debug("%s - %s", self.address_string(), format % args)

    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _error(self, status: int, message: str) -> None:
        self._send_json(status, {"ok": False, "error": message})

    def _authorized(self) -> bool:
        header = self.headers.get("X-MC-Token") or ""
        if header and secrets.compare_digest(header, self.token):
            return True
        cookie_header = self.headers.get("Cookie") or ""
        if cookie_header:
            cookie = SimpleCookie()
            try:
                cookie.load(cookie_header)
            except Exception:
                cookie = None
            if cookie and "mc_token" in cookie:
                if secrets.compare_digest(cookie["mc_token"].value, self.token):
                    return True
        return False

    def _require_auth(self) -> bool:
        if not self._authorized():
            self._error(403, "会话已失效，请刷新页面后重试。")
            return False
        return True

    def _require_mutation_auth(self) -> bool:
        header = self.headers.get("X-MC-Token") or ""
        if not header or not secrets.compare_digest(header, self.token):
            self._error(403, "请求校验失败，请刷新页面后重试。")
            return False
        return True

    def _require_account_scope(self) -> bool:
        """Reject a stale tab's write after another tab switched accounts."""
        path, _ = self._parse_path()
        if path.startswith("/api/audio"):
            return True
        expected = self.headers.get("X-MC-Account")
        if expected is None:
            return True
        active = service.current_scope_id(self.ctx) or ""
        if expected.strip() == active:
            return True
        self._error(409, "账号已切换，请刷新页面后重试。")
        return False

    def _read_json(self) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            raise UserFacingError("请求缺少内容长度。")
        try:
            length = int(length_header)
        except ValueError as exc:
            raise UserFacingError("请求内容长度不正确。") from exc
        if length < 0 or length > MAX_JSON_BODY:
            raise UserFacingError("请求内容过大。")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise UserFacingError("请求内容不是有效的 JSON。") from exc
        if not isinstance(data, dict):
            raise UserFacingError("请求内容格式不正确。")
        return data

    def _parse_path(self) -> tuple[str, dict[str, list[str]]]:
        parsed = urlsplit(self.path)
        return parsed.path, parse_qs(parsed.query)

    # ---------- GET / HEAD ----------
    def do_GET(self) -> None:  # noqa: N802
        path, query = self._parse_path()
        try:
            if path == "/api/health":
                env = self.ctx.env.public()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "app": "mashcut",
                        "name": APP_NAME,
                        "version": APP_VERSION,
                        "ready": env["can_render"],
                        "can_download": env["can_download"],
                    },
                )
                return
            if path in ("/", "/index.html"):
                self._serve_index()
                return
            if path.startswith("/static/"):
                self._serve_static(path[len("/static/"):])
                return
            if path == "/favicon.ico":
                self._serve_static("favicon.svg")
                return
            if path.startswith("/api/"):
                if not self._require_auth():
                    return
                self._handle_api_get(path, query)
                return
            self._error(404, "页面不存在。")
        except UserFacingError as exc:
            self._error(400, exc.message)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception:
            LOG.exception("Unhandled GET error: %s", self.path)
            self._error(500, "服务器处理请求时出错，请查看日志后重试。")

    def do_HEAD(self) -> None:  # noqa: N802
        path, query = self._parse_path()
        try:
            if path == "/api/health":
                self._send_json(200, {"ok": True, "app": "mashcut", "version": APP_VERSION})
                return
            if path.startswith("/api/") and not self._require_auth():
                return
            self._handle_api_get(path, query, head_only=True)
        except UserFacingError as exc:
            self._error(400, exc.message)
        except Exception:
            LOG.exception("Unhandled HEAD error: %s", self.path)
            self._error(500, "服务器处理请求时出错。")

    def _handle_api_get(self, path: str, query: dict[str, list[str]], head_only: bool = False) -> None:
        if path == "/api/state":
            self._send_json(200, service.build_state(self.ctx))
            return
        match = re.fullmatch(r"/api/audio/([A-Za-z0-9_]+)/file", path)
        if match:
            row = self.ctx.db.query_one("SELECT * FROM audio_tracks WHERE id=?", (match.group(1),))
            if not row:
                self._error(404, "音源不存在。")
                return
            file_path = audio_library.track_path(self.ctx, row)
            if not file_path:
                self._error(404, "音源文件不存在。")
                return
            self._serve_file(
                file_path,
                content_type=_audio_content_type(file_path),
                head_only=head_only,
            )
            return
        match = re.fullmatch(r"/api/sources/([A-Za-z0-9_]+)/(thumb|video)", path)
        if match:
            source_id, what = match.groups()
            row = self.ctx.db.query_one("SELECT * FROM sources WHERE id=?", (source_id,))
            if not row or str(row.get("account_id") or "") != str(service.current_scope_id(self.ctx) or ""):
                self._error(404, "素材不存在。")
                return
            if what == "thumb":
                relative = row.get("thumb_path")
                if not relative:
                    self._error(404, "暂无封面。")
                    return
                self._serve_file(self.ctx.paths.abs(relative), content_type="image/jpeg", head_only=head_only)
                return
            relative = row.get("path")
            if not relative or row["status"] != "ready":
                self._error(404, "素材文件尚未就绪。")
                return
            file_path = self.ctx.paths.abs(relative)
            self._serve_file(
                file_path,
                content_type=_video_content_type(file_path),
                head_only=head_only,
            )
            return

        match = re.fullmatch(r"/api/variants/([A-Za-z0-9_]+)/(video|cover|manifest)", path)
        if match:
            variant_id, what = match.groups()
            row = self.ctx.db.query_one(
                "SELECT v.*, b.account_id AS batch_account_id FROM variants v "
                "JOIN batches b ON b.id = v.batch_id WHERE v.id = ?",
                (variant_id,),
            )
            if not row or str(row.get("batch_account_id") or "") != str(service.current_scope_id(self.ctx) or ""):
                self._error(404, "成片不存在。")
                return
            if what == "video":
                if row["status"] != "done" or not row.get("path"):
                    self._error(404, "成片尚未生成完成。")
                    return
                file_path = self.ctx.paths.abs(row["path"])
                download = query.get("download", ["0"])[0] == "1"
                filename = exporter.download_filename(self.ctx, row)
                self._serve_file(
                    file_path,
                    content_type="video/mp4",
                    download_name=filename if download else None,
                    head_only=head_only,
                )
                return
            if what == "cover":
                if not row.get("cover_path"):
                    self._error(404, "暂无封面。")
                    return
                self._serve_file(self.ctx.paths.abs(row["cover_path"]), content_type="image/jpeg", head_only=head_only)
                return
            if what == "manifest":
                if row["status"] != "done" or not row.get("path"):
                    self._error(404, "成片报告尚未生成。")
                    return
                manifest_path = self.ctx.paths.abs(row["path"]).with_suffix(".manifest.json")
                filename = exporter.report_filename(self.ctx, row)
                self._serve_file(
                    manifest_path,
                    content_type="application/json; charset=utf-8",
                    download_name=filename,
                    head_only=head_only,
                )
                return

        self._error(404, "接口不存在。")

    # ---------- POST / PUT / DELETE ----------
    def do_POST(self) -> None:  # noqa: N802
        path, query = self._parse_path()
        try:
            if not self._require_mutation_auth():
                return
            if not self._require_account_scope():
                return
            if path == "/api/accounts":
                data = self._read_json()
                account = service.add_account(
                    self.ctx,
                    str(data.get("handle") or ""),
                    str(data.get("name") or ""),
                    str(data.get("group") or ""),
                )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "account": {
                            "id": account["id"],
                            "handle": account["handle"],
                            "name": account.get("name") or "",
                            "group": account.get("group_name") or "",
                        },
                    },
                )
                return
            match = re.fullmatch(r"/api/accounts/([A-Za-z0-9_]+)/activate", path)
            if match:
                account = service.activate_account(self.ctx, match.group(1))
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "account_id": account["id"],
                        "handle": account["handle"],
                    },
                )
                return
            if path == "/api/settings":
                data = self._read_json()
                handle = service.set_handle(self.ctx, str(data.get("handle") or ""))
                self._send_json(200, {"ok": True, "handle": handle})
                return
            if path == "/api/sources/urls":
                data = self._read_json()
                result = service.add_url_sources(
                    self.ctx,
                    str(data.get("text") or ""),
                    bool(data.get("confirm")),
                    str(data.get("category_id") or ""),
                )
                self._send_json(200, {"ok": True, **result})
                return
            if path == "/api/discoveries":
                data = self._read_json()
                result = service.discover_videos(
                    self.ctx,
                    str(data.get("text") or ""),
                    bool(data.get("confirm")),
                )
                self._send_json(200, {"ok": True, **result})
                return
            match = re.fullmatch(r"/api/discoveries/([A-Za-z0-9_]+)/save", path)
            if match:
                data = self._read_json()
                result = service.save_discovery(
                    self.ctx,
                    match.group(1),
                    data.get("video_ids"),
                    str(data.get("category_id") or ""),
                    bool(data.get("confirm")),
                )
                self._send_json(200, {"ok": True, **result})
                return
            if path == "/api/categories":
                data = self._read_json()
                category = service.create_category(
                    self.ctx,
                    str(data.get("name") or ""),
                    str(data.get("color") or ""),
                )
                self._send_json(200, {"ok": True, "category": category})
                return
            if path == "/api/sources/local":
                self._handle_upload(query)
                return
            match = re.fullmatch(r"/api/sources/([A-Za-z0-9_]+)/retry", path)
            if match:
                job_id = service.retry_source(self.ctx, match.group(1))
                self._send_json(200, {"ok": True, "job_id": job_id})
                return
            if path == "/api/demo/load":
                result = library.import_demo(self.ctx, account_id=service.current_scope_id(self.ctx))
                self._send_json(200, {"ok": True, **result})
                return
            if path == "/api/audio/upload":
                self._handle_audio_upload(query)
                return
            if path == "/api/audio/scan":
                result = service.scan_audio_tracks(self.ctx)
                self._send_json(200, {"ok": True, **result})
                return
            if path == "/api/audio/url":
                data = self._read_json()
                result = service.import_audio_from_url(
                    self.ctx,
                    str(data.get("url") or ""),
                    bool(data.get("confirm")),
                )
                self._send_json(200, {"ok": True, **result})
                return
            if path == "/api/audio/rename":
                data = self._read_json()
                track = service.rename_audio_track(
                    self.ctx,
                    str(data.get("id") or ""),
                    str(data.get("title") or ""),
                )
                self._send_json(200, {"ok": True, "track": track})
                return
            if path == "/api/render":
                data = self._read_json()
                result = service.create_batch(self.ctx, data)
                self._send_json(200, {"ok": True, **result})
                return
            if path == "/api/settings/export-dir":
                data = self._read_json()
                export_dir = service.set_export_dir(self.ctx, str(data.get("path") or ""))
                self._send_json(200, {"ok": True, "export_dir": export_dir})
                return
            match = re.fullmatch(r"/api/batches/([A-Za-z0-9_]+)/cancel", path)
            if match:
                count = service.cancel_batch(self.ctx, match.group(1))
                self._send_json(200, {"ok": True, "cancelled": count})
                return
            match = re.fullmatch(r"/api/batches/([A-Za-z0-9_]+)/export", path)
            if match:
                # Drain an optional JSON body so keep-alive connections stay in sync.
                if self.headers.get("Content-Length") not in (None, "0"):
                    self._read_json()
                result = service.export_batch(self.ctx, match.group(1))
                self._send_json(200, {"ok": True, **result})
                return
            if path == "/api/system/open-output":
                service.open_output_folder(self.ctx)
                self._send_json(200, {"ok": True})
                return
            if path == "/api/system/open-export":
                service.open_export_folder(self.ctx)
                self._send_json(200, {"ok": True})
                return
            if path == "/api/system/pick-export-dir":
                data = self._read_json()
                chosen = exporter.pick_directory(str(data.get("initial") or ""))
                self._send_json(200, {"ok": True, "path": chosen})
                return
            self._error(404, "接口不存在。")
        except UserFacingError as exc:
            self._error(400, exc.message)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception:
            LOG.exception("Unhandled POST error: %s", self.path)
            self._error(500, "服务器处理请求时出错，请查看日志后重试。")

    def do_PUT(self) -> None:  # noqa: N802
        path, _ = self._parse_path()
        if path == "/api/settings":
            self.do_POST()
            return
        try:
            if not self._require_mutation_auth():
                return
            if not self._require_account_scope():
                return
            match = re.fullmatch(r"/api/accounts/([A-Za-z0-9_]+)", path)
            if match:
                data = self._read_json()
                account = service.update_account(
                    self.ctx,
                    match.group(1),
                    str(data.get("name") or ""),
                    str(data.get("group") or "") if "group" in data else None,
                )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "account": {
                            "id": account["id"],
                            "handle": account["handle"],
                            "name": account.get("name") or "",
                            "group": account.get("group_name") or "",
                        },
                    },
                )
                return
            match = re.fullmatch(r"/api/categories/([A-Za-z0-9_]+)", path)
            if match:
                data = self._read_json()
                category = service.update_category(
                    self.ctx,
                    match.group(1),
                    name=data.get("name") if "name" in data else None,
                    color=data.get("color") if "color" in data else None,
                )
                self._send_json(200, {"ok": True, "category": category})
                return
            if path == "/api/sources/category":
                data = self._read_json()
                result = service.set_sources_category(
                    self.ctx,
                    data.get("source_ids"),
                    str(data.get("category_id") or ""),
                )
                self._send_json(200, {"ok": True, **result})
                return
            match = re.fullmatch(r"/api/sources/([A-Za-z0-9_]+)/category", path)
            if match:
                data = self._read_json()
                result = service.set_source_category(
                    self.ctx,
                    match.group(1),
                    str(data.get("category_id") or ""),
                )
                self._send_json(200, {"ok": True, **result})
                return
            self._error(404, "接口不存在。")
        except UserFacingError as exc:
            self._error(400, exc.message)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception:
            LOG.exception("Unhandled PUT error: %s", self.path)
            self._error(500, "服务器处理请求时出错，请查看日志后重试。")

    def do_DELETE(self) -> None:  # noqa: N802
        path, _ = self._parse_path()
        try:
            if not self._require_mutation_auth():
                return
            if not self._require_account_scope():
                return
            match = re.fullmatch(r"/api/accounts/([A-Za-z0-9_]+)", path)
            if match:
                active = service.delete_account(self.ctx, match.group(1))
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "active_account_id": active["id"] if active else None,
                        "handle": active["handle"] if active else "",
                    },
                )
                return
            match = re.fullmatch(r"/api/sources/([A-Za-z0-9_]+)", path)
            if match:
                service.delete_source(self.ctx, match.group(1))
                self._send_json(200, {"ok": True})
                return
            match = re.fullmatch(r"/api/categories/([A-Za-z0-9_]+)", path)
            if match:
                detached = service.delete_category(self.ctx, match.group(1))
                self._send_json(200, {"ok": True, "detached": detached})
                return
            match = re.fullmatch(r"/api/discoveries/([A-Za-z0-9_]+)", path)
            if match:
                service.dismiss_discovery(self.ctx, match.group(1))
                self._send_json(200, {"ok": True})
                return
            match = re.fullmatch(r"/api/audio/([A-Za-z0-9_]+)", path)
            if match:
                service.delete_audio_track(self.ctx, match.group(1))
                self._send_json(200, {"ok": True})
                return
            match = re.fullmatch(r"/api/variants/([A-Za-z0-9_]+)", path)
            if match:
                service.delete_variant(self.ctx, match.group(1))
                self._send_json(200, {"ok": True})
                return
            match = re.fullmatch(r"/api/batches/([A-Za-z0-9_]+)", path)
            if match:
                result = service.delete_batch(self.ctx, match.group(1))
                self._send_json(200, {"ok": True, **result})
                return
            self._error(404, "接口不存在。")
        except UserFacingError as exc:
            self._error(400, exc.message)
        except Exception:
            LOG.exception("Unhandled DELETE error: %s", self.path)
            self._error(500, "服务器处理请求时出错，请查看日志后重试。")

    def _handle_upload(self, query: dict[str, list[str]]) -> None:
        if query.get("confirm", ["0"])[0] != "1":
            self._error(400, "请先勾选原创/授权确认，再导入素材。")
            return
        filename = urllib.parse.unquote(query.get("filename", ["原片.mp4"])[0])
        filename = Path(filename).name
        if not filename:
            self._error(400, "缺少文件名。")
            return
        length_header = self.headers.get("Content-Length")
        try:
            length = int(length_header or "")
        except ValueError:
            self._error(411, "缺少上传文件大小。")
            return
        if length <= 0:
            self._error(400, "没有收到文件内容。")
            return
        if length > MAX_UPLOAD_BYTES:
            self._error(413, "单个文件不能超过 4 GB。")
            return
        temp_path = self.ctx.paths.tmp / f"upload_{uuid.uuid4().hex}.bin"
        remaining = length
        try:
            with temp_path.open("wb") as handle:
                while remaining > 0:
                    chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    handle.write(chunk)
                    remaining -= len(chunk)
            if remaining != 0:
                raise UserFacingError("文件上传中断，请重新选择文件。")
            row = library.import_local_file(
                self.ctx,
                temp_path,
                filename,
                kind="local",
                rights_confirmed=True,
                account_id=service.current_scope_id(self.ctx),
            )
            self._send_json(200, {"ok": True, "source_id": row["id"]})
        except UserFacingError as exc:
            self._error(400, exc.message)
        except Exception:
            LOG.exception("Upload failed for %s", filename)
            self._error(500, "素材导入失败，请查看日志后重试。")
        finally:
            try:
                if temp_path.exists():
                    temp_path.unlink()
            except OSError:
                pass

    def _handle_audio_upload(self, query: dict[str, list[str]]) -> None:
        if query.get("confirm", ["0"])[0] != "1":
            self._error(400, "请先勾选音源授权确认，再上传音源。")
            return
        filename = urllib.parse.unquote(query.get("filename", ["音源.mp3"])[0])
        filename = Path(filename).name
        if not filename:
            self._error(400, "缺少文件名。")
            return
        length_header = self.headers.get("Content-Length")
        try:
            length = int(length_header or "")
        except ValueError:
            self._error(411, "缺少上传文件大小。")
            return
        if length <= 0:
            self._error(400, "没有收到文件内容。")
            return
        if length > MAX_AUDIO_UPLOAD_BYTES:
            self._error(413, "单个音源文件不能超过 512 MB。")
            return
        temp_path = self.ctx.paths.tmp / f"audio_upload_{uuid.uuid4().hex}.bin"
        remaining = length
        try:
            with temp_path.open("wb") as handle:
                while remaining > 0:
                    chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    handle.write(chunk)
                    remaining -= len(chunk)
            if remaining != 0:
                raise UserFacingError("音源上传中断，请重新选择文件。")
            result = audio_library.import_audio(
                self.ctx,
                temp_path,
                filename,
                rights_confirmed=True,
            )
            self._send_json(200, {"ok": True, **result})
        except UserFacingError as exc:
            self._error(400, exc.message)
        except Exception:
            LOG.exception("Audio upload failed for %s", filename)
            self._error(500, "音源导入失败，请查看日志后重试。")
        finally:
            try:
                if temp_path.exists():
                    temp_path.unlink()
            except OSError:
                pass

    # ---------- file serving ----------
    def _serve_index(self) -> None:
        index_path = self.ctx.paths.static / "index.html"
        try:
            html = index_path.read_text(encoding="utf-8")
        except OSError:
            self._error(500, "界面文件缺失，请重新安装工具。")
            return
        html = html.replace("__MC_TOKEN__", self.token)
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Set-Cookie", f"mc_token={self.token}; Path=/; HttpOnly; SameSite=Strict")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
            "font-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        self._security_headers()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _serve_static(self, relative: str) -> None:
        safe = Path(relative)
        if safe.is_absolute() or ".." in safe.parts:
            self._error(404, "文件不存在。")
            return
        base = self.ctx.paths.static.resolve()
        file_path = (base / safe).resolve()
        try:
            file_path.relative_to(base)
        except ValueError:
            self._error(404, "文件不存在。")
            return
        content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        if file_path.suffix == ".js":
            content_type = "text/javascript; charset=utf-8"
        elif file_path.suffix == ".css":
            content_type = "text/css; charset=utf-8"
        elif file_path.suffix == ".svg":
            content_type = "image/svg+xml"
        elif file_path.suffix == ".html":
            content_type = "text/html; charset=utf-8"
        self._serve_file(file_path, content_type=content_type, cache="no-cache")

    def _serve_file(
        self,
        file_path: Path,
        *,
        content_type: str | None = None,
        download_name: str | None = None,
        cache: str = "private, max-age=600",
        head_only: bool = False,
    ) -> None:
        try:
            stat = file_path.stat()
        except OSError:
            self._error(404, "文件不存在。")
            return
        if not file_path.is_file():
            self._error(404, "文件不存在。")
            return
        size = stat.st_size
        start = 0
        end = size - 1
        status = 200
        range_header = self.headers.get("Range")
        if range_header and size > 0:
            match = re.match(r"bytes=(\d*)-(\d*)$", range_header.strip())
            if match:
                first, last = match.groups()
                if first == "" and last == "":
                    pass
                elif first == "":
                    suffix = int(last)
                    if suffix > 0:
                        start = max(0, size - suffix)
                        status = 206
                else:
                    start = int(first)
                    if last:
                        end = min(size - 1, int(last))
                    if start >= size or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self._security_headers()
                        self.end_headers()
                        return
                    status = 206
        length = max(0, end - start + 1)
        if content_type is None:
            content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", cache)
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download_name:
            quoted = urllib.parse.quote(download_name)
            ascii_fallback = re.sub(r"[^A-Za-z0-9._-]", "_", download_name) or "download"
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quoted}",
            )
        self._security_headers()
        self.end_headers()
        if head_only:
            return
        try:
            with file_path.open("rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    block = handle.read(min(CHUNK_SIZE, remaining))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return


def make_server(ctx, host: str = "127.0.0.1", port: int = 0) -> MashCutServer:
    token = secrets.token_urlsafe(32)
    return MashCutServer((host, port), Handler, ctx, token)


def serve_forever(ctx, host: str = "127.0.0.1", port: int = DEFAULT_PORT, open_browser: bool = True) -> str:
    server = None
    last_error: Exception | None = None
    for candidate in range(port, port + 25):
        try:
            server = make_server(ctx, host, candidate)
            port = candidate
            break
        except OSError as exc:
            last_error = exc
            continue
    if server is None:
        raise RuntimeError(f"无法绑定本地端口：{last_error}")
    url = f"http://{host}:{port}"
    if open_browser:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    LOG.info("MashCut %s listening at %s", __version__, url)
    print(f"\n  MashCut 混剪台已启动：{url}\n  关闭此窗口或按 Ctrl+C 退出。\n", flush=True)
    try:
        server.serve_forever(poll_interval=0.35)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.shutdown()
        except Exception:
            pass
        server.server_close()
        ctx.jobs.shutdown()
    return url
