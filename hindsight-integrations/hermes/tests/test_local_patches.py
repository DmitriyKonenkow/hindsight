"""Тесты локальных доработок плагина (не апстрим).

Журналы inject/recall/write/retire, гейт авто-recall, фильтр мусорных наблюдений,
кап числа строк впрыска, инструмент hindsight_retire. Апстрим-тесты гоняются с
выключенным гейтом (autouse-фикстура в conftest.py) — гейт проверяется здесь.
"""

from __future__ import annotations

import json
import sys

from conftest import FakeClient

plugin = sys.modules["hindsight_hermes"]


def _records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _gate_on(monkeypatch):
    monkeypatch.setenv("HINDSIGHT_RECALL_SKIP_SYSTEM", "1")


def test_recall_gate_skips_short_and_system_queries(monkeypatch):
    _gate_on(monkeypatch)
    assert not plugin._recall_worth_asking("да")
    assert not plugin._recall_worth_asking("06:25")
    assert not plugin._recall_worth_asking("[IMPORTANT: You are running as a scheduled cron job. ...")
    assert not plugin._recall_worth_asking("Cronjob Response: daily digest ready")
    assert not plugin._recall_worth_asking("[System: background process finished]")
    assert plugin._recall_worth_asking("какой реранкер используется в hindsight?")


def test_gate_blocks_recall_and_logs_skipped_turn(provider, hermes_env, monkeypatch):
    _gate_on(monkeypatch)
    instance, fake = provider({"recall_sync": True}, client=FakeClient(recall_texts=["случайный факт"]))
    assert instance.prefetch("да") == ""
    assert fake.recalls == []
    rec = _records(hermes_env / "logs" / "hindsight_inject.jsonl")[-1]
    assert rec["skipped"] == "gate" and rec["injected"] is False and rec["query"] == "да"
    # Асинхронный путь тоже не ставит префетч в очередь на таком запросе.
    instance.queue_prefetch("да")
    assert instance._prefetch_thread is None
    instance.shutdown()


def test_gate_keeps_explicit_recall_tool_working(provider, monkeypatch):
    _gate_on(monkeypatch)
    instance, fake = provider({}, client=FakeClient(recall_texts=["полезный факт"]))
    out = instance.handle_tool_call("hindsight_recall", {"query": "да"})
    assert "полезный факт" in out and len(fake.recalls) == 1
    instance.shutdown()


def test_do_recall_caps_lines_and_filters_garbage(provider):
    texts = [f"факт номер {i} про рабочую память" for i in range(12)]
    texts.insert(4, "same_as_fact: null, null]}? Wait, the input is incomplete")
    texts.append("Based on the given data, both options are possible")
    instance, _ = provider({}, client=FakeClient(recall_texts=texts))
    text, count = instance._do_recall("что я знаю про рабочую память агента?")
    lines = text.splitlines()
    assert len(lines) == 8 and count == 8
    assert all("same_as_fact" not in line for line in lines)
    assert all("Based on the given data" not in line for line in lines)
    assert instance._last_filtered_garbage == 2
    instance.shutdown()


def test_recall_max_items_env_overrides_cap(provider, monkeypatch):
    monkeypatch.setenv("HINDSIGHT_RECALL_MAX_ITEMS", "3")
    instance, _ = provider({}, client=FakeClient(recall_texts=[f"факт {i} памяти агента" for i in range(6)]))
    text, count = instance._do_recall("что помню про память агента?")
    assert len(text.splitlines()) == 3 and count == 3
    instance.shutdown()


def test_tool_recall_filters_garbage_and_writes_recall_journal(provider, hermes_env):
    instance, _ = provider(
        {}, client=FakeClient(recall_texts=["полезный факт про память", "Wait, the input is incomplete here"])
    )
    out = instance.handle_tool_call("hindsight_recall", {"query": "что помню про полезный факт памяти?"})
    assert "полезный факт про память" in out and "Wait, the input" not in out
    rec = _records(hermes_env / "logs" / "hindsight_recall.jsonl")[-1]
    assert rec["origin"] == "agent_tool_call" and rec["n_results"] == 1 and rec["filtered_garbage"] == 1
    assert rec["items"][0]["text"].startswith("полезный факт")
    instance.shutdown()


def test_prefetch_writes_injection_journal_with_provenance(provider, hermes_env):
    instance, _ = provider({"recall_sync": True}, client=FakeClient(recall_texts=["аллергия на пенициллин"]))
    block = instance.prefetch("на что у меня аллергия по памяти агента?")
    assert "аллергия на пенициллин" in block
    rec = _records(hermes_env / "logs" / "hindsight_inject.jsonl")[-1]
    assert rec["origin"] == "autoprefetch" and rec["injected"] is True
    assert rec["count"] == 1 and rec["mode"] == "sync"
    assert rec["items"][0]["text"].startswith("аллергия")
    instance.shutdown()


def test_tool_retain_writes_write_journal(provider, hermes_env):
    instance, _ = provider({}, client=FakeClient())
    instance.handle_tool_call("hindsight_retain", {"content": "свежий факт памяти", "context": "тест"})
    wr = _records(hermes_env / "logs" / "hindsight_write.jsonl")[-1]
    assert wr["op"] == "create" and wr["origin"] == "agent" and wr["content_chars"] > 0
    instance.shutdown()


def test_retire_tool_is_exposed_and_never_read_only(provider):
    instance, _ = provider({"memory_mode": "tools"})
    names = {s["name"] for s in instance.get_tool_schemas()}
    assert "hindsight_retire" in names
    assert "hindsight_retire" not in instance.read_only_tool_names()
    instance.shutdown()


def test_retire_requires_long_fragment_and_reason(provider):
    instance, _ = provider({})
    short = instance.handle_tool_call("hindsight_retire", {"text": "коротко", "reason": "x"})
    assert "10+" in short
    no_reason = instance.handle_tool_call(
        "hindsight_retire", {"text": "достаточно длинный фрагмент факта памяти"}
    )
    assert "reason" in no_reason
    instance.shutdown()


def test_retire_search_queries_try_longest_token_first():
    qs = plugin._retire_search_queries("SMOKE-Q-20261225 — тестовый факт проверки гашения")
    assert qs[0] == "SMOKE-Q-20261225" and qs[-1].startswith("SMOKE-Q-20261225")
    assert len(qs) >= 2


def test_retire_is_disabled_for_kanban_workers(provider):
    worker, _ = provider({}, agent_context="kanban")
    assert "hindsight_retire" not in {s["name"] for s in worker.get_tool_schemas()}
    res = worker.handle_tool_call(
        "hindsight_retire", {"text": "достаточно длинный фрагмент факта памяти", "reason": "устарело"}
    )
    assert "disabled" in res
    worker.shutdown()
