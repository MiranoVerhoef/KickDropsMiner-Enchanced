"""Patch a name in every backend module (core/winui_service.py and core/service/*)."""
import importlib
import pkgutil
from contextlib import ExitStack, contextmanager
from unittest import mock

import core.service
import core.winui_service


def _modules():
    yield core.winui_service
    for info in pkgutil.iter_modules(core.service.__path__):
        yield importlib.import_module(f"core.service.{info.name}")


@contextmanager
def patch_backend(name, new=mock.DEFAULT, **kwargs):
    """Like mock.patch.object(module, name), for wherever the backend uses the name."""
    if new is mock.DEFAULT:
        new = mock.MagicMock(**kwargs)
    with ExitStack() as stack:
        for module in _modules():
            if hasattr(module, name):
                stack.enter_context(mock.patch.object(module, name, new))
        yield new
