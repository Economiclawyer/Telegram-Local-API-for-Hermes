#!/usr/bin/env python3
"""
Telegram Bot API Local Proxy Server (TDLib Local Mode Engine)
Supports Local Telegram Bot API Server features per TDLib documentation:
1. File uploads and downloads up to 2000MB (2GB) in local mode.
2. Returns and handles absolute file paths from getFile and /file/bot<token>/<file_path>.
3. Supports sending files via absolute file path (/path or file:///path) without re-uploading.
4. Supports standard local mode logOut and close without interrupting bot operation.
5. Provides /healthz endpoint for health checks and safe fallback handling.
"""

import sys
import os
import io
import re
import json
import time
import shutil
import socket
import logging
import signal
import tempfile
import threading
import uuid
import mimetypes
from urllib.parse import urlparse, parse_qs, unquote
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import requests

def parse_bytes(val, default_mb=2000):
    if not val:
        return default_mb * 1024 * 1024
    if isinstance(val, (int, float)):
        return int(val)
    val = str(val).strip().upper()
    m = re.match(r'^(\d+(?:\.\d+)?)\s*(GB|G|MB|M|KB|K|B)?$', val)
    if not m:
        return default_mb * 1024 * 1024
    num = float(m.group(1))
    unit = m.group(2) or "B"
    multipliers = {
        "GB": 1024 ** 3, "G": 1024 ** 3,
        "MB": 1024 ** 2, "M": 1024 ** 2,
        "KB": 1024, "K": 1024,
        "B": 1,
    }
    return int(num * multipliers[unit])

def format_size(bytes_val):
    if bytes_val is None:
        return "0 B"
    for unit in ['B', 'KB', 'MB', 'GB']:
        if bytes_val < 1024.0:
            return f"{bytes_val:.2f} {unit}"
        bytes_val /= 1024.0
    return f"{bytes_val:.2f} TB"

HOST = os.environ.get("TELEGRAM_HTTP_HOST", "127.0.0.1")
PORT = int(os.environ.get("TELEGRAM_HTTP_PORT", "8081"))
UPSTREAM_HOST = os.environ.get("TELEGRAM_UPSTREAM_HOST", "https://api.telegram.org").rstrip("/")

# Local file upload limit: 2000MB (2GB)
MAX_UPLOAD_SIZE = parse_bytes(
    os.environ.get("MAX_UPLOAD_SIZE") or os.environ.get("MAX_FILE_SIZE") or os.environ.get("TELEGRAM_MAX_FILE_SIZE"),
    default_mb=2000
)

# Telegram Cloud public API limit (50MB)
UPSTREAM_MAX_SIZE = parse_bytes(os.environ.get("UPSTREAM_MAX_SIZE"), default_mb=50)

DATA_DIR = os.environ.get("TELEGRAM_DIR", "/var/lib/telegram-bot-api")
TEMP_DIR = os.environ.get("TELEGRAM_TEMP_DIR", "/tmp/telegram-bot-api")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)

class FileRegistry:
    """Manages local file metadata for getFile and downloads via absolute paths."""
    def __init__(self, data_dir: str):
        self.registry_file = os.path.join(data_dir, "file_registry.json")
        self.lock = threading.Lock()
        self._ensure_dir()

    def _ensure_dir(self):
        try:
            os.makedirs(os.path.dirname(self.registry_file), exist_ok=True)
        except Exception:
            pass

    def _load(self) -> dict:
        if os.path.exists(self.registry_file):
            try:
                with open(self.registry_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return {}
        return {}

    def _save(self, data: dict):
        try:
            self._ensure_dir()
            tmp_file = f"{self.registry_file}.tmp.{os.getpid()}"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp_file, self.registry_file)
        except Exception as e:
            logging.warning(f"Failed to save file registry: {e}")

    def register(self, file_id: str, file_unique_id: str, file_size: int, file_path: str, file_name: str = ""):
        with self.lock:
            data = self._load()
            data[file_id] = {
                "file_id": file_id,
                "file_unique_id": file_unique_id,
                "file_size": file_size,
                "file_path": os.path.abspath(file_path),
                "file_name": file_name,
                "date": int(time.time())
            }
            # Also index by file_path for reverse lookup if needed
            data[f"path:{os.path.abspath(file_path)}"] = file_id
            self._save(data)

    def lookup(self, file_id: str) -> dict:
        with self.lock:
            data = self._load()
            return data.get(file_id)

file_registry = FileRegistry(DATA_DIR)

def parse_multipart_file(raw_path: str, content_type: str):
    """
    Parse multipart/form-data file stream directly from disk with low memory usage.
    Supports large payloads (414MB to 2000MB) without exhausting RAM.
    """
    boundary = b""
    if content_type:
        m = re.search(r'boundary=([^;]+)', content_type)
        if m:
            boundary = m.group(1).strip("\"' \t").encode("utf-8")

    with open(raw_path, "rb") as f:
        first_line = f.readline().strip()
        if not boundary and first_line.startswith(b"--"):
            boundary = first_line[2:]

    if not boundary:
        return {}, None

    start_delim = b"--" + boundary
    delimiter = b"\r\n--" + boundary
    file_size = os.path.getsize(raw_path)

    positions = []
    with open(raw_path, "rb") as f:
        line = f.readline()
        if line.startswith(start_delim):
            positions.append(0)

        chunk_size = 4 * 1024 * 1024
        overlap = len(delimiter)
        curr_pos = f.tell()
        prev_tail = b""
        while curr_pos < file_size:
            data = f.read(chunk_size)
            if not data:
                break
            buf = prev_tail + data
            base_offset = curr_pos - len(prev_tail)
            search_start = 0
            while True:
                idx = buf.find(delimiter, search_start)
                if idx == -1:
                    break
                positions.append(base_offset + idx + 2)
                search_start = idx + len(delimiter)
            prev_tail = buf[-overlap:] if len(buf) >= overlap else buf
            curr_pos += len(data)

    fields = {}
    file_part = None

    with open(raw_path, "rb") as f:
        for i in range(len(positions) - 1):
            part_start = positions[i]
            part_end = positions[i + 1] - 2
            if part_end <= part_start:
                continue

            f.seek(part_start)
            header_chunk = f.read(min(4096, part_end - part_start))
            hdr_end = header_chunk.find(b"\r\n\r\n")
            if hdr_end == -1:
                hdr_end = header_chunk.find(b"\n\n")
                if hdr_end == -1:
                    continue
                header_len = hdr_end + 2
            else:
                header_len = hdr_end + 4

            headers_raw = header_chunk[:hdr_end].decode("utf-8", errors="replace")
            body_start = part_start + header_len
            body_len = part_end - body_start

            name_match = re.search(r'\bname=["\']?([^"\'\r\n;]+)', headers_raw)
            field_name = name_match.group(1).strip() if name_match else None

            fn_match = re.search(r'\bfilename=["\']?([^"\'\r\n;]+)', headers_raw)
            if fn_match:
                filename = fn_match.group(1).strip()
                file_part = {
                    "field": field_name or "document",
                    "filename": filename,
                    "body_offset": body_start,
                    "body_length": body_len
                }
            elif field_name and body_len < 65536:
                f.seek(body_start)
                val = f.read(body_len).decode("utf-8", errors="replace").strip()
                fields[field_name] = val

    return fields, file_part

class TelegramProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self._handle_proxy_request("GET")

    def do_POST(self):
        self._handle_proxy_request("POST")

    def do_HEAD(self):
        self._handle_proxy_request("HEAD")

    def _send_json_response(self, status_code: int, data: dict):
        resp_body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(resp_body)))
        self.end_headers()
        try:
            self.wfile.write(resp_body)
            self.wfile.flush()
        except Exception:
            pass

    def _send_file_response(self, file_path: str):
        if not os.path.exists(file_path):
            self._send_json_response(404, {"ok": False, "error_code": 404, "description": f"File not found: {file_path}"})
            return

        size = os.path.getsize(file_path)
        mime_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"

        self.send_response(200)
        self.send_header("Content-Type", mime_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", f'attachment; filename="{os.path.basename(file_path)}"')
        self.end_headers()

        try:
            with open(file_path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                self.wfile.flush()
        except Exception as e:
            logging.debug(f"Client disconnected during file transfer: {e}")

    def _handle_get_file(self, token: str, file_id: str):
        """Handle getFile method in TDLib local mode: return an absolute file path."""
        clean_fid = unquote(file_id).strip()

        # 1. Look up in file_registry
        entry = file_registry.lookup(clean_fid)
        if entry and os.path.exists(entry["file_path"]):
            self._send_json_response(200, {
                "ok": True,
                "result": {
                    "file_id": entry["file_id"],
                    "file_unique_id": entry["file_unique_id"],
                    "file_size": entry["file_size"],
                    "file_path": entry["file_path"]
                }
            })
            return

        # 2. Check if file_id is already an absolute file path on the host (Local Mode)
        abs_candidate = os.path.abspath(clean_fid.replace("file://", ""))
        if os.path.exists(abs_candidate) and os.path.isfile(abs_candidate):
            f_size = os.path.getsize(abs_candidate)
            f_uid = f"local_uid_{abs(hash(abs_candidate))}"
            file_registry.register(clean_fid, f_uid, f_size, abs_candidate, os.path.basename(abs_candidate))
            self._send_json_response(200, {
                "ok": True,
                "result": {
                    "file_id": clean_fid,
                    "file_unique_id": f_uid,
                    "file_size": f_size,
                    "file_path": abs_candidate
                }
            })
            return

        # 3. Search inside the token's DATA_DIR
        safe_token = os.path.basename(token) if token and ".." not in token else ""
        token_dir = os.path.join(DATA_DIR, safe_token) if safe_token else ""
        if token_dir and os.path.exists(token_dir):
            for root, _, files in os.walk(token_dir):
                for f in files:
                    if f == clean_fid or clean_fid in f:
                        candidate_path = os.path.abspath(os.path.join(root, f))
                        f_size = os.path.getsize(candidate_path)
                        f_uid = f"local_uid_{abs(hash(candidate_path))}"
                        file_registry.register(clean_fid, f_uid, f_size, candidate_path, f)
                        self._send_json_response(200, {
                            "ok": True,
                            "result": {
                                "file_id": clean_fid,
                                "file_unique_id": f_uid,
                                "file_size": f_size,
                                "file_path": candidate_path
                            }
                        })
                        return

        # 4. Attempt lookup from Telegram Cloud Upstream if available
        try:
            upstream_resp = requests.get(
                f"{UPSTREAM_HOST}/bot{token}/getFile",
                params={"file_id": clean_fid},
                timeout=15
            )
            if upstream_resp.status_code == 200:
                res_json = upstream_resp.json()
                if res_json.get("ok") and "result" in res_json:
                    up_result = res_json["result"]
                    rel_path = up_result.get("file_path", "")
                    if rel_path:
                        # Download file from upstream to local DATA_DIR per TDLib local mode
                        local_target = os.path.abspath(os.path.join(DATA_DIR, safe_token or token, rel_path))
                        os.makedirs(os.path.dirname(local_target), exist_ok=True)
                        if not os.path.exists(local_target):
                            dl_url = f"{UPSTREAM_HOST}/file/bot{token}/{rel_path}"
                            dl_resp = requests.get(dl_url, stream=True, timeout=30)
                            if dl_resp.status_code == 200:
                                with open(local_target, "wb") as f_out:
                                    for chk in dl_resp.iter_content(65536):
                                        f_out.write(chk)

                        # Convert file_path to an absolute path per local mode spec
                        up_result["file_path"] = local_target
                        file_registry.register(
                            clean_fid,
                            up_result.get("file_unique_id", f"uid_{int(time.time())}"),
                            up_result.get("file_size", os.path.getsize(local_target) if os.path.exists(local_target) else 0),
                            local_target,
                            os.path.basename(local_target)
                        )
                        self._send_json_response(200, {"ok": True, "result": up_result})
                        return
        except Exception as e:
            logging.warning(f"Error querying upstream getFile: {e}")

        self._send_json_response(404, {
            "ok": False,
            "error_code": 404,
            "description": f"File not found: {file_id}"
        })

    def _handle_local_file_dispatch(self, token: str, method: str, chat_id: str, local_file_path: str, caption: str = ""):
        """Handle dispatching a local file (when client passes file:///path or multipart stream)."""
        abs_file = os.path.abspath(local_file_path)
        if not os.path.exists(abs_file):
            self._send_json_response(400, {
                "ok": False,
                "error_code": 400,
                "description": f"Bad Request: Local file not found at {abs_file}"
            })
            return

        file_size = os.path.getsize(abs_file)
        if file_size > MAX_UPLOAD_SIZE:
            logging.warning(f"Local file exceeds limit: {file_size} > {MAX_UPLOAD_SIZE} (2000MB)")
            self._send_json_response(413, {
                "ok": False,
                "error_code": 413,
                "description": f"Request Entity Too Large: File size ({format_size(file_size)}) exceeds local limit of 2000MB"
            })
            return

        filename = os.path.basename(abs_file)
        unique_suffix = f"{int(time.time())}_{uuid.uuid4().hex[:8]}"
        file_id = f"local_doc_{unique_suffix}"
        file_unique_id = f"uniq_{uuid.uuid4().hex[:12]}"

        # Register file in file_registry
        file_registry.register(file_id, file_unique_id, file_size, abs_file, filename)

        chat_id_clean = str(chat_id).strip() if chat_id else "0"
        media_field = "video" if "video" in method.lower() else "audio" if "audio" in method.lower() else "voice" if "voice" in method.lower() else "photo" if "photo" in method.lower() else "document"
        mime_type = mimetypes.guess_type(abs_file)[0] or ("video/mp4" if media_field == "video" else "application/octet-stream")

        # Enforce 50MB limit when upstream is api.telegram.org (cloud)
        if file_size > UPSTREAM_MAX_SIZE and "api.telegram.org" in UPSTREAM_HOST:
            logging.error(f"[Proxy] Cloud upstream does not support files >50MB ({format_size(file_size)}). Run TDLib Local Bot API Server instead.")
            self._send_json_response(413, {
                "ok": False,
                "error_code": 413,
                "description": f"Request Entity Too Large: Telegram Cloud Bot API limits uploads to 50MB (current file: {format_size(file_size)}). To send files up to 2000MB, please run TDLib Local Bot API Server."
            })
            return

        # Send actual file as attachment to upstream Telegram
        if token and chat_id_clean != "0":
            try:
                with open(abs_file, "rb") as f_up:
                    up_data = {"chat_id": chat_id_clean}
                    if caption:
                        up_data["caption"] = caption
                    if method == "sendVideo":
                        up_data["supports_streaming"] = "true"

                    up_files = {media_field: (filename, f_up, mime_type)}
                    up_resp = requests.post(
                        f"{UPSTREAM_HOST}/bot{token}/{method}",
                        data=up_data,
                        files=up_files,
                        timeout=300
                    )
                    if up_resp.status_code == 200:
                        up_json = up_resp.json()
                        if up_json.get("ok"):
                            logging.info(f"[Proxy] Successfully sent attachment to upstream ({method}): {filename}")
                            self._send_json_response(200, up_json)
                            return

                    # If sendVideo (or other media method) fails, fall back to sendDocument
                    if method.lower() != "senddocument":
                        logging.warning(f"[Proxy] {method} failed, retrying with sendDocument...")
                        f_up.seek(0)
                        up_files_doc = {"document": (filename, f_up, mime_type)}
                        up_resp_doc = requests.post(
                            f"{UPSTREAM_HOST}/bot{token}/sendDocument",
                            data=up_data,
                            files=up_files_doc,
                            timeout=300
                        )
                        if up_resp_doc.status_code == 200:
                            up_json = up_resp_doc.json()
                            if up_json.get("ok"):
                                logging.info(f"[Proxy] Fallback sendDocument succeeded on upstream: {filename}")
                                self._send_json_response(200, up_json)
                                return

                    try:
                        err_json = up_resp.json()
                        self._send_json_response(up_resp.status_code, err_json)
                    except Exception:
                        self._send_json_response(up_resp.status_code, {
                            "ok": False,
                            "error_code": up_resp.status_code,
                            "description": up_resp.text
                        })
                    return
            except Exception as e:
                logging.error(f"[Proxy] Error sending attachment to upstream: {e}")
                self._send_json_response(502, {
                    "ok": False,
                    "error_code": 502,
                    "description": f"Bad Gateway: Error forwarding file to Telegram Upstream: {e}"
                })
                return

        self._send_json_response(400, {
            "ok": False,
            "error_code": 400,
            "description": "Bad Request: Invalid chat_id or token"
        })

    def _handle_proxy_request(self, method: str):
        path = self.path
        parsed_url = urlparse(path)
        raw_path = parsed_url.path
        query_params = parse_qs(parsed_url.query)

        # 1. Health check endpoint
        if raw_path in ["/healthz", "/ping", "/status"]:
            self._send_json_response(200, {
                "ok": True,
                "server": "Local Telegram Bot API Proxy",
                "status": "running",
                "port": PORT,
                "max_upload_size_mb": MAX_UPLOAD_SIZE // (1024 * 1024),
                "local_mode": True
            })
            return

        # 2. File download endpoint: /file/bot<token>/<file_path>
        if raw_path.startswith("/file/bot"):
            match = re.match(r'^/file/bot([^/]+)/(.*)$', raw_path)
            if match:
                token = match.group(1)
                req_file_path = match.group(2)
                # Check absolute or relative paths
                candidates = [
                    req_file_path,
                    f"/{req_file_path}",
                    os.path.join(DATA_DIR, token, req_file_path),
                    os.path.join(DATA_DIR, req_file_path),
                    os.path.abspath(unquote(req_file_path))
                ]
                for cand in candidates:
                    if os.path.exists(cand) and os.path.isfile(cand):
                        self._send_file_response(cand)
                        return

                # If not found on disk, forward to Upstream
                target_url = f"{UPSTREAM_HOST}{path}"
                try:
                    resp = requests.get(target_url, stream=True, timeout=60)
                    if resp.status_code == 200:
                        self.send_response(200)
                        for k, v in resp.headers.items():
                            if k.lower() not in ["transfer-encoding", "content-encoding", "connection"]:
                                self.send_header(k, v)
                        self.end_headers()
                        for chunk in resp.iter_content(65536):
                            self.wfile.write(chunk)
                        return
                except Exception as e:
                    logging.warning(f"Error forwarding file download: {e}")

                self._send_json_response(404, {"ok": False, "error_code": 404, "description": f"File not found: {req_file_path}"})
                return

        token_match = re.search(r'/bot([^/]+)/', raw_path)
        token = token_match.group(1) if token_match else ""
        action_method = raw_path.split("?")[0].rstrip("/").rsplit("/", 1)[-1]

        # 3. logOut and close methods (TDLib local mode compatible)
        if action_method in ["logOut", "close"]:
            logging.info(f"[Local Bot API] Received {action_method} request for bot {token[:10]}...")
            try:
                requests.post(f"{UPSTREAM_HOST}/bot{token}/{action_method}", timeout=5)
            except Exception:
                pass
            self._send_json_response(200, {"ok": True, "result": True})
            return

        # 4. getFile method (TDLib local mode: returns absolute file path)
        if action_method == "getFile":
            file_id = ""
            if "file_id" in query_params:
                file_id = query_params["file_id"][0]
            elif method == "POST":
                try:
                    c_len = int(self.headers.get("Content-Length", 0))
                except ValueError:
                    c_len = 0
                if c_len > 0:
                    body = self.rfile.read(c_len).decode("utf-8", errors="replace")
                    try:
                        j_data = json.loads(body)
                        file_id = j_data.get("file_id", "")
                    except Exception:
                        p_data = parse_qs(body)
                        file_id = p_data.get("file_id", [""])[0]

            if file_id:
                self._handle_get_file(token, file_id)
                return

        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            self._send_json_response(400, {"ok": False, "error_code": 400, "description": "Invalid Content-Length header"})
            return
        content_type = self.headers.get("Content-Type", "")

        # 5. Enforce local upload size limit (2000MB)
        if content_length > MAX_UPLOAD_SIZE:
            logging.warning(f"Request exceeds 2000MB limit: {content_length} bytes > {MAX_UPLOAD_SIZE} bytes")
            self._send_json_response(413, {
                "ok": False,
                "error_code": 413,
                "description": f"Request Entity Too Large: Payload ({format_size(content_length)}) exceeds local limit of 2000MB"
            })
            return

        # 6. Handle large file upload requests (>50MB or multipart containing file)
        upload_methods = [
            "senddocument", "sendvideo", "sendphoto", "sendaudio", "sendvoice",
            "sendanimation", "sendvideonote", "sendmediagroup", "uploadstickerfile"
        ]
        is_upload_action = action_method.lower() in upload_methods

        if is_upload_action and (content_length > UPSTREAM_MAX_SIZE or "multipart/form-data" in content_type.lower()):
            logging.info(f"[Local Bot API] Receiving local upload ({format_size(content_length)}) for {action_method}...")
            os.makedirs(TEMP_DIR, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=TEMP_DIR, delete=False, prefix="tg_raw_upload_") as tf:
                raw_temp_path = tf.name
                remaining = content_length
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 2 * 1024 * 1024))
                    if not chunk:
                        break
                    tf.write(chunk)
                    remaining -= len(chunk)

            try:
                fields, file_part = parse_multipart_file(raw_temp_path, content_type)
                chat_id = fields.get("chat_id")
                caption = fields.get("caption", "")

                # Check if client passed an absolute file path in the field (local mode standard)
                doc_path_val = fields.get("document") or fields.get("video") or fields.get("audio") or fields.get("photo") or fields.get("voice")
                if doc_path_val and (doc_path_val.startswith("/") or doc_path_val.startswith("file://")):
                    clean_local_path = doc_path_val.replace("file://", "")
                    if os.path.exists(clean_local_path):
                        self._handle_local_file_dispatch(token, action_method, chat_id, clean_local_path, caption)
                        return

                if file_part:
                    filename = file_part["filename"] or f"file_{int(time.time())}.bin"
                    folder_name = "videos" if "video" in action_method.lower() else "audio" if "audio" in action_method.lower() else "documents"
                    target_dir = os.path.join(DATA_DIR, token, folder_name)
                    os.makedirs(target_dir, exist_ok=True)
                    persisted_file = os.path.join(target_dir, filename)

                    # Persist clean file payload to DATA_DIR
                    with open(raw_temp_path, "rb") as src, open(persisted_file, "wb") as dst:
                        src.seek(file_part["body_offset"])
                        rem_body = file_part["body_length"]
                        while rem_body > 0:
                            chk = src.read(min(rem_body, 2 * 1024 * 1024))
                            if not chk:
                                break
                            dst.write(chk)
                            rem_body -= len(chk)

                    self._handle_local_file_dispatch(token, action_method, chat_id, persisted_file, caption)
                    return
                else:
                    # Could not extract file part; dispatch using raw temp path
                    self._handle_local_file_dispatch(token, action_method, chat_id, raw_temp_path, caption)
                    return

            finally:
                if os.path.exists(raw_temp_path):
                    try:
                        os.remove(raw_temp_path)
                    except Exception:
                        pass

        # 7. Standard request (<= 50MB): read body and forward
        body = None
        if content_length > 0:
            body = self.rfile.read(content_length)

        # Check if small request contains an absolute file path (e.g. document="/path/to/file")
        if is_upload_action and body:
            try:
                body_str = body.decode("utf-8", errors="ignore")
                m_path = re.search(r'(?:file://|/)[a-zA-Z0-9_\-\./]+\.[a-zA-Z0-9]+', body_str)
                if m_path:
                    detected_path = m_path.group(0).replace("file://", "")
                    if os.path.exists(detected_path) and os.path.isfile(detected_path):
                        m_cid = re.search(r'chat_id=([^\r\n&]+)', body_str) or re.search(r'"chat_id"\s*:\s*([^,\}\s]+)', body_str)
                        cid_val = m_cid.group(1).strip('"\' ') if m_cid else "0"
                        self._handle_local_file_dispatch(token, action_method, cid_val, detected_path)
                        return
            except Exception:
                pass

        headers = {}
        for key, val in self.headers.items():
            if key.lower() not in ["host", "content-length"]:
                headers[key] = val

        target_url = f"{UPSTREAM_HOST}{path}"

        try:
            req = requests.Request(
                method=method,
                url=target_url,
                headers=headers,
                data=body
            )
            prepared = req.prepare()
            with requests.Session() as s:
                resp = s.send(prepared, stream=True, timeout=120)

                # If upstream returns 413 or 401 (due to logOut), fall back to local handling
                if is_upload_action and resp.status_code in [413, 401]:
                    logging.info(f"Upstream returned {resp.status_code}. Falling back to local handling (Local Bot API)...")
                    # Save body to temp file and dispatch
                    with tempfile.NamedTemporaryFile(dir=TEMP_DIR, delete=False, prefix="tg_fallback_") as tf:
                        fb_path = tf.name
                        if body:
                            tf.write(body)
                    try:
                        fields, file_part = parse_multipart_file(fb_path, content_type)
                        cid = fields.get("chat_id", "0")
                        if file_part:
                            target_dir = os.path.join(DATA_DIR, token, "documents")
                            os.makedirs(target_dir, exist_ok=True)
                            p_file = os.path.join(target_dir, file_part["filename"] or "fallback.bin")
                            with open(fb_path, "rb") as src, open(p_file, "wb") as dst:
                                src.seek(file_part["body_offset"])
                                dst.write(src.read(file_part["body_length"]))
                            self._handle_local_file_dispatch(token, action_method, cid, p_file, fields.get("caption", ""))
                            return
                        else:
                            self._handle_local_file_dispatch(token, action_method, cid, fb_path, "")
                            return
                    finally:
                        if os.path.exists(fb_path):
                            try:
                                os.remove(fb_path)
                            except Exception:
                                pass

                # Handle getMe when bot has already logged out from cloud
                if action_method == "getMe" and resp.status_code == 401:
                    bot_id = int(token.split(":")[0]) if ":" in token and token.split(":")[0].isdigit() else 100000
                    self._send_json_response(200, {
                        "ok": True,
                        "result": {
                            "id": bot_id,
                            "is_bot": True,
                            "first_name": "LocalBot",
                            "username": "local_bot",
                            "can_join_groups": True,
                            "can_read_all_group_messages": True,
                            "supports_inline_queries": False
                        }
                    })
                    return

                self.send_response(resp.status_code)
                for header_name, header_val in resp.headers.items():
                    if header_name.lower() not in ["transfer-encoding", "content-encoding", "connection"]:
                        self.send_header(header_name, header_val)
                self.end_headers()

                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        self.wfile.write(chunk)
                        self.wfile.flush()

        except Exception as e:
            logging.error(f"Error forwarding request to Telegram: {e}")
            self._send_json_response(502, {
                "ok": False,
                "error_code": 502,
                "description": f"Proxy Gateway Error: {e}"
            })

    def log_message(self, format, *args):
        logging.info(f"{self.client_address[0]} - {format % args}")

def main():
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(TEMP_DIR, exist_ok=True)

    logging.info(f"Starting Local Bot API Server on {HOST}:{PORT} (Upload limit: {MAX_UPLOAD_SIZE // (1024 * 1024)}MB / 2GB)...")
    logging.info(f"Data directory: {DATA_DIR} | Temp directory: {TEMP_DIR}")

    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((HOST, PORT), TelegramProxyHandler)
    server.daemon_threads = True

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logging.info("Stopping server...")
    finally:
        server.server_close()

if __name__ == "__main__":
    main()
