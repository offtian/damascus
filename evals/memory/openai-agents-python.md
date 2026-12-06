Memory notes for fixing issues in openai/openai-agents-python, drawn only from PRs merged before 2026-07-01.

## Writing tests

- Tests never call real models: an autouse conftest fixture fails `get_response`/`stream_response`. Drive runs with `FakeModel` from `tests/fake_model.py` (`set_next_output`, `add_multiple_turn_outputs`, pass an exception to simulate a failure) and the builders in `tests/test_responses.py` (`get_text_message`, `get_function_tool_call`, `get_handoff_tool_call`, `get_final_output_message`). (#3111, #3132, #2688)
- To test a model class directly, mark the test `@pytest.mark.allow_call_model_methods` and pass a dummy client with `chat.completions.create` and `base_url`. (#3298, #3312)
- Shared helpers live in `tests/utils/`: `factories.py`, `hitl.py` for approval scenarios, `simple_session.py`. (#3111, #3132)
- Make concurrency tests deterministic with `asyncio.Event`: the slow task sets `started`, the failing task awaits it before raising, then assert the sibling saw `CancelledError` and did not complete. No sleeps; reviewers reject racy tests. (#3187, #3239)
- Reviewers ask for `pytest.mark.parametrize` with `pytest.param(..., id=...)` instead of copied test bodies. (#3077, #3166, #3657)
- Check spans with `SPAN_PROCESSOR_TESTING.get_ordered_spans(including_empty=True)` and `span.export()`; check logs with `caplog.at_level(logging.WARNING, logger="openai.agents")`. (#3111, #3312)
- For no-mutation fixes, deepcopy the input, call, then assert it equals the copy and the stored value `is not` the input. (#3382, #3201)
- Import optional extras (modal, e2b, daytona, mongodb) lazily inside tests, not at module top, or collection fails without the extra. (#2984)
- The regression test must reproduce the reported path, e.g. the multi-turn conversion, and cover streaming and non-streaming. (#3506, #3298)
- For a missing export, add it to `src/agents/__init__.py` and an import test like `tests/test_exception_exports.py`. (#3210, #3490)

## Where things live in `src/agents/`

- Tool argument parsing and `failure_error_function`: `tool.py`. Parallel tool execution: `run_internal/tool_execution.py`. Approval planning: `run_internal/tool_planning.py`. Guardrails: `run_internal/guardrails.py`. Server conversation tracking: `run_internal/oai_conversation.py`. (#3166, #2584, #3229, #3239, #3621)
- Chat Completions: `models/chatcmpl_converter.py`, `models/chatcmpl_stream_handler.py`, `models/openai_chatcompletions.py`. Responses: `models/openai_responses.py`. (#3312, #3506, #2626)
- `remove_all_tools` in `extensions/handoff_filters.py` keeps an explicit list of tool item types; new item types must be added there and in `tests/test_extension_filters.py`. (#2700, #2885, #3095, #3386)
- Sessions: `memory/` (SQLite, compaction) and `extensions/memory/` (SQLAlchemy, Redis, MongoDB, Dapr, AdvancedSQLite). Span types: `tracing/span_data.py`. (#3349, #3483)

## Compatibility rules seen in review

- Do not turn a lossy but working path into a hard error. By default keep running, log a warning and use a safe fallback; raise `UserError` only under the opt-in `strict_feature_validation=True`. (#3298, #3312, #3314)
- New limits default to off. Expose them as a small dataclass appended as an optional config field (`None` disables, non-`None` values validated as positive), not as module globals. (#3278)
- Validate configuration before any network or disk work, e.g. a git subpath before cloning. (#3276)
- Replace `assert` in public paths with `UserError`; validate fields in `__post_init__` or the settings constructor. (#3339, #3234, #3272)
- Treat an explicit `None` in nested optional settings as unset. (#3254)
- Tool errors must flow through the `FunctionTool` failure pipeline, not be turned into output locally; `failure_error_function=None` means raise. (#2598, #2584)
- If an optional dependency API is missing in the declared floor, raise the floor instead of `hasattr` feature checks. (#2902)

## Common bug classes and their fixes

- Mutating caller data: copy schemas and buffers before strict-schema conversion or normalisation. (#3382, #3134, #3385, #3201, #3114)
- Truthiness and type gaps: `all([])` is `True`; output text content can be `None`; a ChatCompletion can have `choices=None`; `isinstance(x, dict)` misses other `Mapping`s; an empty dict can overwrite buffered provider metadata. (#3554, #3394, #2883, #3375, #2850, #3700, #3506)
- When one of several concurrent tasks raises, cancel and await the siblings before re-raising, and let fatal `BaseException`s win over ordinary errors. (#3239, #3187, #2584)
- Never swallow the caller's `CancelledError`; recover partial results only when the inner task is done, not cancelled, and has no exception. (#2714, #2762)
- Retries: fallback attempts count against `max_retry_attempts`; retry an `ExceptionGroup` only if every nested error is transient; re-raise cancellation. (#2703)
- Do not share an `asyncio.Lock` across event loops; use `threading.Lock` for process-wide registries. Track objects by reference, not `id()` integers, which get reused. (#2725, #2902, #3621)
- Respect `_debug.DONT_LOG_TOOL_DATA` and `RunConfig(trace_include_sensitive_data=False)` in errors, logs and spans; raise the redacted error outside the `except` block. (#3485, #3111, #3088, #3687)
- Reject non-object JSON tool input with `ModelBehaviorError` ("expected a JSON object"). (#3166, #3135)
- Skip the `needs_approval` checker when the approval status is already resolved, in planning and at execution time. (#3229, #3259)
- Session backends: make writes atomic, skip corrupt items on pop, preserve `created_at`, and restore full history (not the `limit` window) when a replacement fails. (#3349, #3247, #3305, #3202, #3117)
- `__slots__` must list every attribute and use tuple form. (#3483, #3534)
- Streaming: queue the terminal raw event before raising on `response.failed`, and surface run-loop exceptions after `stream_events()` ends. (#3107, #2931)
- Serialising arbitrary tool output: call `model_dump` only on `BaseModel`, guard `dataclasses.asdict`, fall back to `str()`. (#2608)
