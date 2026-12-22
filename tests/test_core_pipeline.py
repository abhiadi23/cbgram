"""CBGRAM_PIPELINE: rangeway + the N_m3u8DL-RE fork, against the mock data centre."""

import os

import pytest

from pyrogram import core_transfer
from tests.test_core_transfer import MB, FakeClient, dl, make_dc  # noqa: F401

cbcrypto = core_transfer.cbcrypto
FORK = os.environ.get("CBGRAM_FORK_BIN")
pytestmark = pytest.mark.skipif(not hasattr(cbcrypto, "pipeline_download"), reason="cbcrypto without the pipeline")


@pytest.fixture
def spy(monkeypatch):
    calls = []
    real = cbcrypto.pipeline_download

    def run(**kw):
        calls.append(kw)
        return real(**kw)

    monkeypatch.setattr(cbcrypto, "pipeline_download", run)
    monkeypatch.setenv("CBGRAM_PIPELINE", "1")
    return calls


def test_off_by_default(make_dc, tmp_path, spy, monkeypatch):
    monkeypatch.delenv("CBGRAM_PIPELINE")
    data = os.urandom(7 * MB + 5)
    ok, got = dl(FakeClient(make_dc(files={42: data})), data, tmp_path)
    assert ok and got == data and not spy


@pytest.mark.skipif(not FORK, reason="set CBGRAM_FORK_BIN")
def test_download_through_the_fork(make_dc, tmp_path, spy):
    data = os.urandom(23 * MB + 5)
    seen = []
    ok, got = dl(FakeClient(make_dc(files={42: data})), data, tmp_path, lambda cur, total: seen.append(cur))
    assert ok and got == data and len(spy) == 1
    assert seen[-1] == len(data) and seen == sorted(seen)
    assert os.listdir(tmp_path) == ["f.bin"]


def test_missing_binary_falls_back_to_native(make_dc, tmp_path, spy, monkeypatch):
    monkeypatch.setenv("CBGRAM_FORK_BIN", str(tmp_path / "nope"))
    data = os.urandom(7 * MB + 5)
    ok, got = dl(FakeClient(make_dc(files={42: data})), data, tmp_path)
    assert ok and got == data and len(spy) == 1
    assert os.listdir(tmp_path) == ["f.bin"]


def test_a_crashing_binary_falls_back_to_native_and_leaves_nothing(make_dc, tmp_path, spy, monkeypatch):
    fake = tmp_path / "fake"
    fake.write_text("#!/bin/sh\nexit 3\n")
    fake.chmod(0o755)
    monkeypatch.setenv("CBGRAM_FORK_BIN", str(fake))
    data = os.urandom(7 * MB + 5)
    ok, got = dl(FakeClient(make_dc(files={42: data})), data, tmp_path)
    assert ok and got == data
    assert sorted(os.listdir(tmp_path)) == ["f.bin", "fake"]
