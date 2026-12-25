# Локальные патчи Hermes-плагина Hindsight

Форк несёт локальные правки поверх upstream
[`hindsightai/hindsight`](https://github.com/hindsightai/hindsight) (бывш. `vectorize-io/hindsight`),
каталог `hindsight-integrations/hermes`. База — тег **`integrations/hermes/v2.1.3`** (`605f5a9b5`).

Ветка с патчами: **`hermes-local-v2`**. Прежняя ветка `hermes-local` (база 1.2.4) осталась в истории
форка как есть; возврат — `hermes plugins install DmitriyKonenkow/hindsight/hindsight-integrations/hermes --ref <SHA старой ветки>`.

## Что апстрим 2.1.3 уже делает сам (наши патчи 1.2.4 больше не нужны)

- Даты в строках впрыска: `текст (mentioned: YYYY-MM-DD) [occurred: …]`, в локальной таймзоне (`_format_memory`, issue #4697).
- Подсказка в промпте: «когда память устарела/неверна, сохрани новое через `hindsight_retain`».
- Гигиена retain: впрыснутый recall, вложения и пути агента не утекают обратно в память.

## Что осталось локальным (портировано на 2.1.3)

### 1. Журналы памяти (inject / recall / write / retire)
`_audit_path()`, `_log_injection()` (+ротация 32 МБ в `.1`, `HINDSIGHT_INJECT_LOG`), `_log_retire()`
(`HINDSIGHT_RETIRE_LOG`), `_log_recall()` (`HINDSIGHT_RECALL_LOG`), `_log_write()` (`HINDSIGHT_WRITE_LOG`),
`_injection_item()` (провенанс в момент впрыска: id, тип, score, mentioned_at, source, tags, document_id,
n_source_facts, текст≤2000). Пути считаются в момент вызова от `get_hermes_home()`.

Пишут:
- `_finish_prefetch` → `hindsight_inject.jsonl`: query, injected, count, mode sync/async, method, items, filtered_garbage, chars;
- `prefetch` (гейт) → та же строка с `skipped: "gate"`;
- `_tool_recall` → `hindsight_recall.jsonl`: origin `agent_tool_call`, n_results, items, filtered_garbage;
- `_tool_retain` → `hindsight_write.jsonl`: op `create`, banks, content_chars, has_context, tags;
- `_tool_retire` → `hindsight_retire.jsonl` (гашение/восстановление/пересборка + снимок улики) и `hindsight_write.jsonl`.

На эти файлы опираются `scripts/hindsight_monitor.py`, `hindsight_usage.py`, `memory_session_audit.py`,
`memory_session_review.py`, `memory_statebank.py`, `memory_counterfactual.py` и ежедневный отчёт памяти.

### 2. Гейт авто-recall
`_SKIP_RECALL_PREFIXES`, `_SKIP_RECALL_MIN_CHARS=12`, `_recall_worth_asking()`; вызов в `prefetch()` и
`queue_prefetch()`. Короткие (<12 символов) и системные (`[important:`, `Cronjob Response:`, `[system:`,
`[background`) ходы не запускают авто-recall: реранкер на них даёт высокий скор случайным фактам.
Явный `hindsight_recall` работает всегда. Ручка: `HINDSIGHT_RECALL_SKIP_SYSTEM=0` — выключить гейт.

### 3. Фильтр мусорных наблюдений
`_GARBAGE_RE` / `_is_garbage()`: артефакты экстрактора (`same_as_fact: null`, «the input is incomplete»,
«Wait, the input», «Based on the given data, both», «Assuming the NEW and EXISTING») отбрасываются и в
авто-впрыске, и в `hindsight_recall`.

### 4. Кап числа строк впрыска
`_do_recall()`: в контекст уходит не больше 8 строк (`HINDSIGHT_RECALL_MAX_ITEMS`); счётчик — тоже
min(строк, кап). Апстрим ограничивает только токенами (`recall_max_tokens`).

### 5. Инструмент `hindsight_retire` (+ журнал гашений)
`RETIRE_SCHEMA`, `_tool_retire()`, запись в `_TOOL_HANDLERS`, выдача в `get_tool_schemas()` (кроме
`memory_mode=context` и read-only воркеров: `_writes_disabled`). `action=retire|restore`, `scope=auto|fact|rebuild`:
- наблюдения курировать нельзя (`PATCH` → 400), поэтому гасятся исходные факты (`source_memory_ids`)
  и вызывается `clear_memory_observations` (сброс производных + пересборка);
- `scope='auto'` при цели-наблюдении не гасит молча, а требует явного `rebuild`/`fact`;
- фрагмент ≥10 символов, нечёткое совпадение → отказ со списком кандидатов, `reason` обязателен;
- поиск факта — `_retire_search_queries()`: сервер ищет подстрокой, поэтому сначала самый длинный
  токен фрагмента (модель цитирует строку по памяти, тире/пунктуация расходятся), потом весь фрагмент;
- `action='restore', ids=[...]` откатывает; каждый вызов пишется в `hindsight_retire.jsonl`;
- возвращаются `ids` для отката.

Заголовок блока впрыска с протоколом коррекции живёт **не в коде**, а в `hindsight/config.json →
recall_prompt_preamble` (апстрим подставляет его вместо своего заголовка).

## Как обновляться с апстрима

```bash
cd /opt/data/repos/hindsight-fork
git fetch upstream --tags
git checkout -B hermes-local-v2 integrations/hermes/vX.Y.Z   # новый тег апстрима
# перенести блоки «локальная доработка» (grep -n "локальная доработка" __init__.py)
# и правки тестов: conftest.py (autouse-фикстура _local_recall_gate_off),
# test_provider.py (список инструментов в test_context_mode_...), tests/test_local_patches.py
git push --force-with-lease origin hermes-local-v2
```

Установка/переустановка из форка (подкаталог, ветка — дефолтная ветка форка, либо `--ref <SHA>`):

```bash
hermes plugins install DmitriyKonenkow/hindsight/hindsight-integrations/hermes \
  --force --yes-deps --enable
hermes memory status          # Status: available
# живой гейтвей подхватывает плагин без рестарта:
# gateway.control_socket.reload_gateway_plugins(Path("/opt/data"))
```

## Проверено (2026-12-25)

- `pytest tests` на патче: 336 passed, 1 failed — `test_local_runtime.py::test_starting_the_daemon_passes_the_config_through_and_returns_its_url`
  падает и на чистом апстриме в этом окружении (нет `hindsight-embed` провайдера в тестовой среде).
- `tests/test_local_patches.py`: 11 тестов на гейт, кап, фильтр мусора, журналы и `hindsight_retire`.
- E2E на живом гейтвее: см. `logs/hindsight_inject.jsonl` после установки.
