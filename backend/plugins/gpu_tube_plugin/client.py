"""HTTP client for the liuyu GPU tube-cutting service.

Stdlib only: the portable Windows Python used by the main application has no
``requests``.  The client speaks the service's small JSON API:

    GET    /v1/health
    POST   /v1/jobs
    GET    /v1/jobs/<id>
    GET    /v1/jobs/<id>/result
    DELETE /v1/jobs/<id>

The STEP file is sent inside the JSON body as base64 by default.  This works
whether the service runs on the same Windows host, in WSL, or on the 2x3090
server.  ``step_mode="path"`` skips the transfer when both sides share a
filesystem and uses the service-side path.
"""
from __future__ import annotations

import base64
import gzip
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional


class GpuTubeError(RuntimeError):
    """Service call failed (transport, job failure, invalid response)."""

    def __init__(self, message: str, *, status: Optional[int] = None,
                 job_id: Optional[str] = None, log_tail: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.job_id = job_id
        self.log_tail = log_tail


class GpuTubeUnsupported(GpuTubeError):
    """The request needs a feature the GPU service does not implement.

    The caller should fall back to the native OCP engine; retrying the same
    request on the GPU service will never succeed.
    """


class GpuTubeClient:
    def __init__(self, config: dict):
        self.config = dict(config)
        self.url = str(self.config.get("url") or "http://127.0.0.1:5888").rstrip("/")
        self.token = str(self.config.get("token") or "")
        self.timeout_s = float(self.config.get("timeout_s") or 1800)
        self.health_timeout_s = float(self.config.get("health_timeout_s") or 3)
        self.poll_s = float(self.config.get("poll_s") or 0.4)
        self.step_mode = str(self.config.get("step_mode") or "base64").lower()
        # The service is loopback/LAN.  Ignore HTTP_PROXY so a corporate proxy
        # cannot intercept a 100 MB localhost result download.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # ------------------------------------------------------------------ HTTP
    def _headers(self) -> dict:
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept-Encoding": "gzip",
        }
        if self.token:
            headers["X-API-Key"] = self.token
        return headers

    def _open(self, method: str, path: str, *, body: Optional[bytes] = None,
              timeout: Optional[float] = None):
        request = urllib.request.Request(
            self.url + path, data=body, method=method, headers=self._headers())
        try:
            return self._opener.open(
                request, timeout=timeout or self.health_timeout_s)
        except urllib.error.HTTPError as exc:
            payload = b""
            try:
                payload = exc.read()
            except Exception:  # noqa: BLE001 - best effort error body
                pass
            message = f"HTTP {exc.code}"
            data = {}
            try:
                data = json.loads(payload.decode("utf-8", "replace"))
                message = str(data.get("error") or message)
            except Exception:  # noqa: BLE001
                text = payload.decode("utf-8", "replace").strip()
                if text:
                    message = f"HTTP {exc.code}: {text[:500]}"
            if exc.code == 501:
                raise GpuTubeUnsupported(message, status=exc.code) from exc
            raise GpuTubeError(message, status=exc.code) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise GpuTubeError(f"无法连接 GPU 切管服务 {self.url}: {exc}") from exc

    def _json(self, method: str, path: str, *, body: Optional[dict] = None,
              timeout: Optional[float] = None, raw_body: Optional[bytes] = None) -> dict:
        payload = raw_body
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        response = self._open(method, path, body=payload, timeout=timeout)
        data = response.read()
        try:
            parsed = json.loads(data.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise GpuTubeError(
                f"GPU 服务返回了非 JSON 响应（{len(data)} bytes）") from exc
        if not isinstance(parsed, dict):
            raise GpuTubeError("GPU 服务返回的 JSON 不是对象")
        return parsed

    # ------------------------------------------------------------------ API
    def health(self, timeout: Optional[float] = None) -> dict:
        return self._json("GET", "/v1/health",
                          timeout=timeout or self.health_timeout_s)

    def submit(self, step_path: str, *, step_name: str, options: dict,
               timeout: Optional[float] = None) -> dict:
        if self.step_mode == "path":
            body = {
                "step_path": str(Path(step_path).resolve()),
                "step_name": step_name,
                "options": options,
            }
        else:
            data = Path(step_path).read_bytes()
            if not data:
                raise GpuTubeError(f"STEP 文件为空：{step_path}")
            body = {
                "step_b64": base64.b64encode(data).decode("ascii"),
                "step_name": step_name,
                "options": options,
            }
        return self._json("POST", "/v1/jobs", body=body,
                          timeout=timeout or max(30.0, min(120.0, self.timeout_s)))

    def status(self, job_id: str) -> dict:
        return self._json("GET", f"/v1/jobs/{job_id}", timeout=10.0)

    def result(self, job_id: str, *, timeout: Optional[float] = None):
        response = self._open("GET", f"/v1/jobs/{job_id}/result",
                              timeout=timeout or self.timeout_s)
        headers = dict(response.headers.items())
        try:
            data = response.read()
            encoding = str(headers.get("Content-Encoding") or "").lower()
            if "gzip" in encoding:
                data = gzip.decompress(data)
            parsed = json.loads(data.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise GpuTubeError(
                f"GPU 测量结果不是有效 JSON（job {job_id}）", job_id=job_id) from exc
        return parsed, headers

    def release(self, job_id: str) -> None:
        try:
            self._json("DELETE", f"/v1/jobs/{job_id}", timeout=3.0)
        except Exception:  # noqa: BLE001 - cleanup is best effort
            pass

    # ------------------------------------------------------------------ flow
    def measure_file(
        self,
        step_path: str,
        *,
        options: dict,
        progress: Optional[Callable[[int, str], None]] = None,
        timeout_s: Optional[float] = None,
    ) -> tuple[dict, dict]:
        """Submit, poll, and download one measurement.

        Returns ``(raw_measurement, service_meta)`` where ``raw_measurement``
        is the native ``measurement_cpp.json`` object (sections_full etc.).
        """
        timeout = float(timeout_s or self.timeout_s)
        deadline = time.monotonic() + timeout
        step_name = Path(step_path).name
        submitted = self.submit(step_path, step_name=step_name, options=options)
        job_id = str(submitted.get("job_id") or "")
        if not job_id:
            raise GpuTubeError("GPU 服务没有返回 job_id")

        last_error = None
        transient = 0
        try:
            while True:
                if time.monotonic() >= deadline:
                    self.release(job_id)
                    raise GpuTubeError(
                        f"GPU 切管超时（{timeout:.0f} s，job {job_id}）",
                        job_id=job_id)
                try:
                    status = self.status(job_id)
                    transient = 0
                except GpuTubeError as exc:
                    # A short connection blip should not discard a running GPU
                    # job; retry a few times before reporting.
                    transient += 1
                    last_error = exc
                    if transient >= 8:
                        raise
                    time.sleep(max(0.2, self.poll_s))
                    continue

                state = str(status.get("state") or "")
                pct = status.get("progress")
                stage = str(status.get("stage") or "")
                if progress is not None:
                    try:
                        mapped = 2 + int(round(max(0, min(96, float(pct or 0))) * 0.96))
                        progress(min(97, mapped), stage or "GPU 切管")
                    except Exception:  # noqa: BLE001 - UI callback never breaks
                        pass

                if state == "succeeded":
                    break
                if state in ("failed", "cancelled"):
                    message = str(status.get("error") or status.get("log_tail") or
                                  f"GPU 任务{state}")
                    raise GpuTubeError(message, job_id=job_id,
                                       log_tail=status.get("log_tail"))
                time.sleep(max(0.1, min(self.poll_s, max(0.1, deadline - time.monotonic()))))

            raw, headers = self.result(job_id)
            meta = {
                "job_id": job_id,
                "elapsed_s": _float(status.get("elapsed_s")),
                "gpu": status.get("gpu"),
                "service_version": headers.get("X-Liuyu-Service-Version") or "1",
                "result_bytes": headers.get("X-Liuyu-Result-Bytes"),
                "stage": status.get("stage"),
            }
            return raw, meta
        except GpuTubeError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise GpuTubeError(f"GPU 切管失败：{type(exc).__name__}: {exc}",
                               job_id=job_id) from (last_error or exc)
        finally:
            # The result is already downloaded (or the job failed).  Releasing
            # here keeps the service work dir bounded even if the host process
            # is long-lived.
            self.release(job_id)


def _float(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
