"""Discover Bolt listeners and register them on the Socket Mode app."""

from __future__ import annotations

import os
from collections.abc import Iterable
from importlib import import_module
from logging import Logger
from pkgutil import iter_modules

from setuptools import find_packages
from slack_bolt import App as BoltApp, BoltResponse
from slack_bolt.error import BoltUnhandledRequestError

from core.slack_client import slack_client
from core.slack_diagnostics import log_dispatch_error


class App(BoltApp):
    def __init__(self) -> None:
        super().__init__(
            client=slack_client,
            raise_error_for_unhandled_request=True,
            signing_secret=os.getenv("SLACK_SIGNING_TOKEN"),
        )

        cwd = os.getcwd()
        modules = self._find_modules(path=cwd)
        self._load_listeners(modules=modules, package=cwd)

        self.error(self.errors_handler)

    @staticmethod
    def _find_modules(path: str) -> set[str]:
        modules = set()

        for pkg in find_packages(path):
            modules.add(pkg)
            pkg_path = path + "/" + pkg.replace(".", "/")

            for info in iter_modules([pkg_path]):
                if not info.ispkg:
                    modules.add(pkg + "." + info.name)

        return modules

    def _load_listeners(self, modules: Iterable[str], package: str) -> None:
        for module_name in modules:
            if "listeners" not in module_name:
                continue

            try:
                module = import_module(package=package, name=module_name)
            except ModuleNotFoundError:
                continue

            register_fn = getattr(module, "register", None)
            if not register_fn:
                raise RuntimeError(f"module '{module}' is missing 'register' function")

            register_fn(self)

    @staticmethod
    def errors_handler(logger: Logger, error: Exception, body: dict | None = None) -> BoltResponse:
        if isinstance(error, BoltUnhandledRequestError):
            log_dispatch_error(error, body or {}, unhandled=True)
            return BoltResponse(status=200)

        log_dispatch_error(error, body or {})
        return BoltResponse(status=500, body="Internal Error")
