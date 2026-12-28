-- Allow draft generation through the OpenCode harness.
--
-- This is the only migration that manages the provider, harness, and effort checks
-- on public.generations. Extend the lists here instead of adding another file:
-- every migration runs again on each backend start, so two files with different
-- lists would fight over the same rows. One statement keeps the change atomic; if
-- it fails, the previous checks stay in place. Individual model catalogs narrow the
-- effort list further.

ALTER TABLE public.generations
    DROP CONSTRAINT IF EXISTS generations_model_provider_check,
    DROP CONSTRAINT IF EXISTS generations_harness_check,
    DROP CONSTRAINT IF EXISTS generations_thinking_effort_check,
    DROP CONSTRAINT IF EXISTS generations_check,
    ADD CONSTRAINT generations_model_provider_check
        CHECK (model_provider IN ('codex', 'claude', 'openrouter', 'xai', 'deepseek', 'magpie')),
    ADD CONSTRAINT generations_harness_check
        CHECK (harness IN ('codex', 'claude-code', 'grok-build', 'opencode')),
    ADD CONSTRAINT generations_thinking_effort_check
        CHECK (thinking_effort IN ('default', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')),
    ADD CONSTRAINT generations_check
        CHECK (
            (model_provider = 'codex' AND harness IN ('codex', 'opencode')) OR
            (model_provider = 'claude' AND harness IN ('claude-code', 'opencode')) OR
            (model_provider = 'openrouter' AND harness IN ('codex', 'claude-code', 'opencode')) OR
            (model_provider = 'xai' AND harness IN ('grok-build', 'opencode')) OR
            (model_provider = 'deepseek' AND harness IN ('codex', 'opencode')) OR
            (model_provider = 'magpie' AND harness IN ('claude-code', 'codex', 'opencode'))
        );
