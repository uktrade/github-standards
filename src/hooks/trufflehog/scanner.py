import os
import socket

from anyio import run_process, Path
from io import StringIO

from proxy import Proxy
from typing import List


from src.hooks.config import (
    DEFAULT_PROXY_DIRECTORY,
    TRUFFLEHOG_EXCLUSIONS_FILE_PATH,
    LOGGER,
    TRUFFLEHOG_PROXY,
    TRUFFLEHOG_INFO_LOG_LEVEL,
    TRUFFLEHOG_SUCCESS_CODE,
    TRUFFLEHOG_VERBOSE_LOG_LEVEL,
)
from src.proxy.plugins import OutgoingRequestInterceptorPlugin
from src.hooks.presidio.path_filter import PathFilter

logger = LOGGER


class TrufflehogScanResult:
    def __init__(self, detected_keys: str | None = None) -> None:
        self.detected_keys = detected_keys

    def __str__(self) -> str:
        with StringIO() as output_buffer:
            output_buffer.write("--------SECURITY SCAN SUMMARY--------")
            if self.detected_keys:
                output_buffer.write(self.detected_keys)
                output_buffer.write(
                    "\n\nTO EXCLUDE THESE FILES FROM BEING SCANNED FOR SECURITY DATA, FOLLOW THE INSTRUCTIONS AT https://github.com/uktrade/github-standards?tab=readme-ov-file#excluding-false-positives"
                )
            else:
                output_buffer.write("No security issues detected")
            return output_buffer.getvalue()


class TrufflehogScanner:
    def __init__(
        self,
        verbose: bool = False,
        paths: List[str] | None = None,
    ) -> None:
        self.verbose = verbose
        self.paths = paths if paths else []

    async def _get_args(
        self,
        paths: List[str],
        github_action: bool = False,
        allowed_vendor_codes: List[str] = [],
    ) -> List[str]:
        trufflehog_log_level = TRUFFLEHOG_VERBOSE_LOG_LEVEL if self.verbose else TRUFFLEHOG_INFO_LOG_LEVEL

        exclusions_file_exists = await Path(TRUFFLEHOG_EXCLUSIONS_FILE_PATH).exists()

        if github_action:
            # Scan all files in this branch
            paths_to_scan = [f"file://{paths[0]}"]
            scan_mode = "git"
        else:
            # Scan the files passed in
            scan_mode = "filesystem"
            paths_to_scan = paths
            # trufflehog's --exclude-paths is not applied to files passed in explicitly,
            # so filter them here using the same regexes from the exclusions file
            if exclusions_file_exists:
                path_filter = PathFilter()
                exclusions = await path_filter._get_exclusions(TRUFFLEHOG_EXCLUSIONS_FILE_PATH)
                paths_to_scan = [path for path in paths_to_scan if not path_filter._is_path_excluded(path, exclusions)]

        trufflehog_cmd_args = [
            "trufflehog",
            scan_mode,
            "--fail",
            "--no-update",
            "--results=verified,unknown",
            f"--log-level={trufflehog_log_level}",
        ]

        if github_action:
            trufflehog_cmd_args.append("--since-commit=main")

        if exclusions_file_exists:
            logger.debug("Security scanner exclusions file loaded")
            trufflehog_cmd_args.append(f"--exclude-paths={TRUFFLEHOG_EXCLUSIONS_FILE_PATH}")

        trufflehog_detectors = ",".join(allowed_vendor_codes)
        logger.debug(
            "A subset of detectors have been configured, using these instead of running all detectors: %s",
            trufflehog_detectors,
        )
        trufflehog_cmd_args.append(f"--include-detectors={trufflehog_detectors}")

        trufflehog_cmd_args.extend(paths_to_scan)  # type: ignore

        logger.debug("Running trufflehog command '%s'", " ".join(trufflehog_cmd_args))

        return trufflehog_cmd_args

    def _get_trufflehog_env_vars(self):
        env = dict(os.environ)
        env["HTTP_PROXY"] = TRUFFLEHOG_PROXY
        env["HTTPS_PROXY"] = TRUFFLEHOG_PROXY
        return env

    def _wake_proxy_for_shutdown(self, proxy: Proxy):
        # proxy.py acceptors only check for shutdown when select(timeout=1) returns, adding ~1s to every run. Flag them
        # to stop, then open a dummy connection so select() wakes immediately. Because this relies on proxy.py
        # internals, never let it fail the hook (worst case shutdown is slow again)
        try:
            for acceptor in proxy.acceptors.acceptors:
                acceptor.running.set()
            with socket.create_connection(("127.0.0.1", proxy.flags.port), timeout=1):
                pass
        except Exception:
            logger.debug("Unable to wake proxy.py acceptors for a fast shutdown", exc_info=True)

    async def scan(
        self,
        github_action: bool = False,
        allowed_vendor_endpoints: List[str] = [],
        allowed_vendor_codes: List[str] = [],
    ) -> TrufflehogScanResult:
        # A cyber condition has been applied to using trufflehog, where the endpoints called by the trufflehog scanner
        # need to be monitored. We don't have that in place currently, so for now use proxy.py running locally and block
        # any requests made by trufflehog that have not been explicitly allowed

        logger.debug("Using the %s folder for storing proxy.py data", DEFAULT_PROXY_DIRECTORY)
        with Proxy(
            port=8899,
            num_acceptors=1,
            plugins=[OutgoingRequestInterceptorPlugin],
            log_level="ERROR",
            enable_events=False,
            input_args=[
                "--allowed-trufflehog-vendor-endpoints",
                ",".join(allowed_vendor_endpoints),
                "--cache-dir",
                f"{DEFAULT_PROXY_DIRECTORY}/cache",
            ],
            data_dir=DEFAULT_PROXY_DIRECTORY,
            ca_cert_dir=f"{DEFAULT_PROXY_DIRECTORY}/certs",
        ) as proxy:
            env = self._get_trufflehog_env_vars()

            args = await self._get_args(
                self.paths,
                github_action,
                allowed_vendor_codes,
            )
            try:
                trufflehog_run = await run_process(
                    args,
                    check=False,
                    env=env,
                )
            finally:
                self._wake_proxy_for_shutdown(proxy)

            logger.debug("Trufflehog returncode was '%s'", trufflehog_run.returncode)
            if trufflehog_run.returncode != TRUFFLEHOG_SUCCESS_CODE:
                logger.debug("Trufflehog security scan failed with result: %s", trufflehog_run.stderr.decode())
                return TrufflehogScanResult(trufflehog_run.stdout.decode())

            logger.debug("Trufflehog security scan successfully completed with result: %s", trufflehog_run.stdout.decode())
            return TrufflehogScanResult()
