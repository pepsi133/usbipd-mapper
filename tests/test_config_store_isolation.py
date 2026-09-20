"""closure D10: no test reaches the real config store by default.

``tests/conftest.py`` sets ``USBIPD_MAPPER_CONFIG_DIR`` to a per-test scratch
directory for every test. ``context.resolve_config_dir`` honours that
variable below ``--config-dir`` and above the per-context default, so an
unmocked command in any test lands in ``tmp_path`` instead of the user's
live ``%APPDATA%\\usbipd-mapper``.
"""

import os
from pathlib import Path

from usbipd_mapper import context


def test_every_test_starts_with_the_config_store_pointed_at_a_scratch_dir(tmp_path):
    value = os.environ.get(context.CONFIG_DIR_ENV_VAR)
    assert value, f"{context.CONFIG_DIR_ENV_VAR} is not set for this test"
    assert Path(value) == tmp_path


def test_the_scratch_dir_wins_over_every_per_context_default(tmp_path):
    for ctx in (context.Context.WINDOWS, context.Context.WSL, context.Context.GUEST):
        assert context.resolve_config_dir(ctx) == tmp_path
