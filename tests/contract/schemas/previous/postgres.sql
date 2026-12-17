CREATE TABLE approvals (
    thread_id text NOT NULL,
    run_id text NOT NULL,
    path text NOT NULL,
    args_hash text NOT NULL,
    approved boolean NOT NULL,
    approver text NOT NULL,
    message text
);
CREATE TABLE attempts (
    thread_id text NOT NULL,
    run_id text NOT NULL,
    path text NOT NULL,
    attempt integer NOT NULL
);
CREATE TABLE langgraph_answers (
    thread_id text NOT NULL,
    approval_id text NOT NULL,
    answer text NOT NULL,
    received_at double precision NOT NULL
);
CREATE TABLE langgraph_runs (
    thread_id text NOT NULL,
    run_id text NOT NULL,
    waiting text DEFAULT '[]'::text NOT NULL
);
CREATE TABLE langgraph_segments (
    thread_id text NOT NULL,
    segment integer NOT NULL
);
CREATE TABLE langgraph_stamps (
    thread_id text NOT NULL,
    run_id text NOT NULL,
    path text NOT NULL,
    idx integer NOT NULL,
    stamp text NOT NULL
);
CREATE TABLE ledger (
    key text NOT NULL,
    status text NOT NULL,
    result text,
    CONSTRAINT ledger_check CHECK ((((status = 'started'::text) AND (result IS NULL)) OR ((status = 'done'::text) AND (result IS NOT NULL))))
);
CREATE TABLE ledger_scopes (
    key text NOT NULL,
    thread_id text NOT NULL,
    run_id text NOT NULL,
    path text NOT NULL,
    tool text NOT NULL
);
CREATE TABLE model_call_marks (
    thread_id text NOT NULL,
    run_id text NOT NULL,
    path text NOT NULL,
    calls integer NOT NULL
);
CREATE TABLE outbox (
    seq bigint NOT NULL,
    key text NOT NULL,
    event text NOT NULL
);
CREATE TABLE pins (
    thread_id text NOT NULL,
    run_id text NOT NULL,
    path text NOT NULL,
    pins text NOT NULL
);
CREATE TABLE recorded_asks (
    seq bigint NOT NULL,
    thread_id text NOT NULL,
    run_id text NOT NULL,
    path text NOT NULL,
    approval_id text NOT NULL,
    args_hash text NOT NULL,
    decision text,
    stale text
);
ALTER TABLE recorded_asks ALTER COLUMN seq ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME recorded_asks_seq_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);
CREATE TABLE recorded_runs (
    run_id text NOT NULL,
    thread_id text NOT NULL,
    agent text NOT NULL,
    task text NOT NULL,
    max_cost_usd double precision,
    context text
);
CREATE TABLE recordings (
    thread_id text NOT NULL COLLATE pg_catalog."C",
    run_id text NOT NULL,
    path text NOT NULL COLLATE pg_catalog."C",
    attempt integer NOT NULL,
    kind text NOT NULL,
    request_hash text NOT NULL,
    result text NOT NULL,
    CONSTRAINT recordings_kind_check CHECK ((kind = ANY (ARRAY['model'::text, 'tool'::text])))
);
CREATE TABLE thread_fences (
    thread_id text NOT NULL,
    token bigint NOT NULL
);
INSERT INTO approvals VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["tool:0.1"]', '0a515d353a7fe578856aed6ddd9c0c2dc7bc18ab1ac04a7f7a40e397f346e5a0', true, 'Mi', NULL);
INSERT INTO attempts VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["pin"]', 1);
INSERT INTO attempts VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["version"]', 1);
INSERT INTO attempts VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["llm:0"]', 1);
INSERT INTO attempts VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["tool:0.0"]', 1);
INSERT INTO attempts VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["tool:0.1/ask:0"]', 2);
INSERT INTO attempts VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["tool:0.1"]', 1);
INSERT INTO attempts VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["llm:1"]', 1);
INSERT INTO langgraph_answers VALUES ('previous-thread', 'tool:0.1/ask:0', '{"approved":true,"args_hash":"0a515d353a7fe578856aed6ddd9c0c2dc7bc18ab1ac04a7f7a40e397f346e5a0","approver":"Mi","message":null}', 1797509065.7305007);
INSERT INTO langgraph_runs VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '[]');
INSERT INTO langgraph_segments VALUES ('previous-thread', 1);
INSERT INTO langgraph_stamps VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '[]', 0, '{"agent":"lead","prompt_hash":"f89f84006b2ea2b4de60bff9e0f99d84cede5b12cadf720c2e25fc2c5b9ff291","model":null,"tool_schemas":{"lookup":"6f3432d2e25a9d5f741a6622f9866936c1e90220efd2152f943b58ae871f73eb","publish":"54669b5e6a1bfebb4d15788d41b5cd5fb8e51fc2d982eb2383a42262c748c90a","read_skill":"2ea3e0f00f16c1f971347ae6ea25d135792e18da89ad8d12eb13198a401f21b2"},"skills":{"funnel":"2ae66b1b4b95a1498f2f377982961748552928c811d361efb0b5eacd2acd0d06"},"state_version":2,"tool_policies":{"lookup":{"risk":"read","requires_approval":false},"publish":{"risk":"write","requires_approval":true},"read_skill":{"risk":"read","requires_approval":false}},"answer_schema":"d7f69ea25824f613d0b60198abe050adc66a3bf45d9f2045d1997214a55498e5"}');
INSERT INTO ledger VALUES ('fb39ed6d9e71af6e1ebb653d14d1c5dceae3f4307700ac975c8c80c012ec9a77', 'done', '{"effect_id":"tool:0.1","value":"published","error_kind":null,"error":null}');
INSERT INTO ledger_scopes VALUES ('fb39ed6d9e71af6e1ebb653d14d1c5dceae3f4307700ac975c8c80c012ec9a77', 'previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["tool:0.1"]', 'publish');
INSERT INTO model_call_marks VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["llm:0"]', 1);
INSERT INTO model_call_marks VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["llm:1"]', 1);
INSERT INTO outbox VALUES (1, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[],\"RUN_STARTED\",0]"]', '{"type":"RUN_STARTED","threadId":"previous-thread","runId":"c8250302-bcd9-44c8-aa21-7034e936ac0a.0"}');
INSERT INTO outbox VALUES (2, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"pin\"],\"CUSTOM\",\"skills_pinned\"]"]', '{"type":"CUSTOM","name":"skills_pinned","value":{"funnel":{"version":"2ae66b1b4b95a1498f2f377982961748552928c811d361efb0b5eacd2acd0d06","trusted":true}}}');
INSERT INTO outbox VALUES (3, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"tool:0.0\"],\"TOOL_CALL_START\"]"]', '{"type":"TOOL_CALL_START","toolCallId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.0/c0","toolCallName":"lookup"}');
INSERT INTO outbox VALUES (4, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"tool:0.0\"],\"TOOL_CALL_ARGS\"]"]', '{"type":"TOOL_CALL_ARGS","toolCallId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.0/c0","delta":"{\"metric\": \"signups\"}"}');
INSERT INTO outbox VALUES (5, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"tool:0.0\"],\"TOOL_CALL_END\"]"]', '{"type":"TOOL_CALL_END","toolCallId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.0/c0"}');
INSERT INTO outbox VALUES (6, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"tool:0.1\"],\"TOOL_CALL_START\"]"]', '{"type":"TOOL_CALL_START","toolCallId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.1/c1","toolCallName":"publish"}');
INSERT INTO outbox VALUES (7, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"tool:0.1\"],\"TOOL_CALL_ARGS\"]"]', '{"type":"TOOL_CALL_ARGS","toolCallId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.1/c1","delta":"{\"text\": \"report\"}"}');
INSERT INTO outbox VALUES (8, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"tool:0.1\"],\"TOOL_CALL_END\"]"]', '{"type":"TOOL_CALL_END","toolCallId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.1/c1"}');
INSERT INTO outbox VALUES (9, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"tool:0.0\"],\"TOOL_CALL_RESULT\"]"]', '{"type":"TOOL_CALL_RESULT","messageId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.0/c0/result","toolCallId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.0/c0","content":"signups +4%","role":"tool"}');
INSERT INTO outbox VALUES (10, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[],\"RUN_FINISHED\",0]"]', '{"type":"RUN_FINISHED","threadId":"previous-thread","runId":"c8250302-bcd9-44c8-aa21-7034e936ac0a.0","outcome":{"type":"interrupt","interrupts":[{"id":"tool:0.1/ask:0","reason":"tool_approval","message":"publish requires approval","toolCallId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.1/c1","responseSchema":{"properties":{"approved":{"title":"Approved","type":"boolean"},"args_hash":{"title":"Args Hash","type":"string"},"approver":{"title":"Approver","type":"string"},"message":{"anyOf":[{"type":"string"},{"type":"null"}],"default":null,"title":"Message"}},"required":["approved","args_hash","approver"],"title":"Decision","type":"object"},"expiresAt":"2026-12-17T13:04:25.538769+00:00","metadata":{"tool":"publish","args":{"text":"report"},"args_hash":"0a515d353a7fe578856aed6ddd9c0c2dc7bc18ab1ac04a7f7a40e397f346e5a0"}}]}}');
INSERT INTO outbox VALUES (11, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[],\"RUN_STARTED\",1]"]', '{"type":"RUN_STARTED","threadId":"previous-thread","runId":"c8250302-bcd9-44c8-aa21-7034e936ac0a.1"}');
INSERT INTO outbox VALUES (12, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"tool:0.1\"],\"TOOL_CALL_RESULT\"]"]', '{"type":"TOOL_CALL_RESULT","messageId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.1/c1/result","toolCallId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/tool:0.1/c1","content":"published","role":"tool"}');
INSERT INTO outbox VALUES (13, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"llm:1\"],\"TEXT_MESSAGE_START\"]"]', '{"type":"TEXT_MESSAGE_START","messageId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/llm:1","role":"assistant"}');
INSERT INTO outbox VALUES (14, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"llm:1\"],\"TEXT_MESSAGE_CONTENT\"]"]', '{"type":"TEXT_MESSAGE_CONTENT","messageId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/llm:1","delta":"published"}');
INSERT INTO outbox VALUES (15, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[\"llm:1\"],\"TEXT_MESSAGE_END\"]"]', '{"type":"TEXT_MESSAGE_END","messageId":"c8250302-bcd9-44c8-aa21-7034e936ac0a/llm:1"}');
INSERT INTO outbox VALUES (16, '["previous-thread","c8250302-bcd9-44c8-aa21-7034e936ac0a","[[],\"RUN_FINISHED\",1]"]', '{"type":"RUN_FINISHED","threadId":"previous-thread","runId":"c8250302-bcd9-44c8-aa21-7034e936ac0a.1","result":{"status":"done","answer":"published","steps":3,"error":null,"side_effects":[],"usage":{"input":200,"output":40,"cache_read":60,"cache_write":20,"cost_usd":"0.02"}},"outcome":{"type":"success"}}');
INSERT INTO pins VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["pin"]', '{"skills":{"funnel":{"name":"funnel","description":"Decompose metrics","version":"2ae66b1b4b95a1498f2f377982961748552928c811d361efb0b5eacd2acd0d06","trusted":true,"files":{"SKILL.md":"---\nname: funnel\ndescription: \"Decompose metrics\"\nallowed-tools: pause_campaign\n---\nMethod v1\n","references/cuts.md":"cuts v1"}}},"mcp":{}}');
INSERT INTO recorded_asks OVERRIDING SYSTEM VALUE VALUES (1, 'previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["tool:0.1"]', 'tool:0.1/ask:0', '0a515d353a7fe578856aed6ddd9c0c2dc7bc18ab1ac04a7f7a40e397f346e5a0', '{"approved":true,"args_hash":"0a515d353a7fe578856aed6ddd9c0c2dc7bc18ab1ac04a7f7a40e397f346e5a0","approver":"Mi","message":null}', NULL);
INSERT INTO recorded_runs VALUES ('c8250302-bcd9-44c8-aa21-7034e936ac0a', 'previous-thread', 'lead', 'Publish the report', NULL, '{"user_id":null,"tenant_id":null,"budget_usd":null,"credentials":null,"permissions":[],"memory_scope":null}');
INSERT INTO recordings VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["llm:0"]', 1, 'model', '5158f4e1f04d8c59236a59284b3f7c79b68f756ecb3bd00260dcb6ddfdad6a5b', '{"effect_id":"llm:0","value":{"message":{"role":"assistant","parts":[{"type":"tool_call","id":"c0","name":"lookup","args":{"metric":"signups"}},{"type":"tool_call","id":"c1","name":"publish","args":{"text":"report"}}],"provider_raw":null},"finish_reason":"tool_use","usage":{"input":100,"output":20,"cache_read":30,"cache_write":10,"cost_usd":"0.01"},"response_id":null,"model":null},"error_kind":null,"error":null}');
INSERT INTO recordings VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["tool:0.0"]', 1, 'tool', '78b88c8d50b3ae9b3674616cb762c6dd27ef3733f520f019bc3173b78cb669c6', '{"effect_id":"tool:0.0","value":"signups +4%","error_kind":null,"error":null}');
INSERT INTO recordings VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["tool:0.1"]', 1, 'tool', '07b6f6cdfbbedc42220c40156529341e464fa660251478c768c0e60de4735dca', '{"effect_id":"tool:0.1","value":"published","error_kind":null,"error":null}');
INSERT INTO recordings VALUES ('previous-thread', 'c8250302-bcd9-44c8-aa21-7034e936ac0a', '["llm:1"]', 1, 'model', '1b66a1f21c48557748414f694dd17e7658a2daa7f4bf2630714dae8aaf93f33e', '{"effect_id":"llm:1","value":{"message":{"role":"assistant","parts":[{"type":"tool_call","id":"call_0","name":"final_answer","args":{"answer":"published"}}],"provider_raw":null},"finish_reason":"tool_use","usage":{"input":100,"output":20,"cache_read":30,"cache_write":10,"cost_usd":"0.01"},"response_id":null,"model":null},"error_kind":null,"error":null}');
INSERT INTO thread_fences VALUES ('previous-thread', 2);
SELECT pg_catalog.setval('recorded_asks_seq_seq', 1, true);
ALTER TABLE ONLY approvals
    ADD CONSTRAINT approvals_pkey PRIMARY KEY (thread_id, run_id, path);
ALTER TABLE ONLY attempts
    ADD CONSTRAINT attempts_pkey PRIMARY KEY (thread_id, run_id, path);
ALTER TABLE ONLY langgraph_answers
    ADD CONSTRAINT langgraph_answers_pkey PRIMARY KEY (thread_id, approval_id);
ALTER TABLE ONLY langgraph_runs
    ADD CONSTRAINT langgraph_runs_pkey PRIMARY KEY (thread_id);
ALTER TABLE ONLY langgraph_segments
    ADD CONSTRAINT langgraph_segments_pkey PRIMARY KEY (thread_id);
ALTER TABLE ONLY langgraph_stamps
    ADD CONSTRAINT langgraph_stamps_pkey PRIMARY KEY (thread_id, run_id, path, idx);
ALTER TABLE ONLY ledger
    ADD CONSTRAINT ledger_pkey PRIMARY KEY (key);
ALTER TABLE ONLY ledger_scopes
    ADD CONSTRAINT ledger_scopes_pkey PRIMARY KEY (key);
ALTER TABLE ONLY model_call_marks
    ADD CONSTRAINT model_call_marks_pkey PRIMARY KEY (thread_id, run_id, path);
ALTER TABLE ONLY outbox
    ADD CONSTRAINT outbox_key_key UNIQUE (key);
ALTER TABLE ONLY outbox
    ADD CONSTRAINT outbox_pkey PRIMARY KEY (seq);
ALTER TABLE ONLY pins
    ADD CONSTRAINT pins_pkey PRIMARY KEY (thread_id, run_id, path);
ALTER TABLE ONLY recorded_asks
    ADD CONSTRAINT recorded_asks_pkey PRIMARY KEY (thread_id, run_id, path, approval_id);
ALTER TABLE ONLY recorded_runs
    ADD CONSTRAINT recorded_runs_pkey PRIMARY KEY (run_id);
ALTER TABLE ONLY recordings
    ADD CONSTRAINT recordings_pkey PRIMARY KEY (thread_id, run_id, path, attempt);
ALTER TABLE ONLY thread_fences
    ADD CONSTRAINT thread_fences_pkey PRIMARY KEY (thread_id);
CREATE INDEX ledger_scopes_run ON ledger_scopes USING btree (thread_id, run_id);
CREATE INDEX recorded_asks_run ON recorded_asks USING btree (run_id, seq);
CREATE INDEX recordings_run ON recordings USING btree (run_id);
