"""Tests for DeepSeek Flash low-thinking mode, expanded thinking budgets, and runtime config reload."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import generate
import hud
import judge
import settings_config as config
import styles
import userconfig


class ThinkingModeAndBudgetTests(unittest.TestCase):
    def test_deepseek_flash_low_thinking_preset_exists_and_is_valid_json(self):
        preset_map = dict(generate.EXTRA_BODY_PRESETS)
        self.assertIn("DeepSeek Flash 低思考", preset_map)
        parsed = json.loads(preset_map["DeepSeek Flash 低思考"])
        self.assertEqual(parsed, {"thinking": {"type": "enabled"}, "reasoning_effort": "low"})
        self.assertTrue(generate.is_thinking_enabled(parsed))
        self.assertEqual(
            generate.request_max_tokens(parsed, model="deepseek-flash"),
            generate.THINKING_LOW_MAX_TOKENS,
        )

    def test_request_max_tokens_expands_for_manual_thinking_json(self):
        # Non-thinking keeps compact 300-token budget
        self.assertEqual(
            generate.request_max_tokens({"thinking": {"type": "disabled"}}, model="deepseek-flash"),
            generate.DEFAULT_MAX_TOKENS,
        )
        self.assertEqual(
            generate.request_max_tokens({"enable_thinking": False}, model="qwen3-8b"),
            generate.DEFAULT_MAX_TOKENS,
        )
        self.assertEqual(
            generate.request_max_tokens({}, model="deepseek-chat"),
            generate.DEFAULT_MAX_TOKENS,
        )
        # Low-effort thinking gets THINKING_LOW_MAX_TOKENS (4096)
        for extra in (
            {"thinking": {"type": "enabled"}, "reasoning_effort": "low"},
            {"reasoning_effort": "low"},
            {"reasoning_effort": "minimal"},
            {"reasoning": {"effort": "low"}},
        ):
            with self.subTest(extra=extra):
                self.assertEqual(
                    generate.request_max_tokens(extra, model="deepseek-flash"),
                    generate.THINKING_LOW_MAX_TOKENS,
                )
        # General / high thinking or explicit {} on default-thinking model gets THINKING_MAX_TOKENS (8192)
        for extra, model in (
            ({"thinking": {"type": "enabled"}}, "deepseek-flash"),
            ({"thinking": {"type": "enabled"}, "reasoning_effort": "high"}, "deepseek-flash"),
            ({"enable_thinking": True}, "qwen3-8b"),
            ({"reasoning_effort": "medium"}, "gpt-5"),
            ({}, "deepseek-flash"),
            ({}, "deepseek-reasoner"),
        ):
            with self.subTest(extra=extra, model=model):
                self.assertEqual(
                    generate.request_max_tokens(extra, model=model),
                    generate.THINKING_MAX_TOKENS,
                )
        # Explicit max_tokens always wins; Anthropic budget_tokens always stays strictly below max_tokens
        self.assertEqual(
            generate.request_max_tokens(
                {"thinking": {"type": "enabled"}, "reasoning_effort": "low", "max_tokens": 6000},
                model="deepseek-flash",
            ),
            6000,
        )
        self.assertEqual(
            generate.request_max_tokens(
                {"thinking": {"type": "enabled", "budget_tokens": 10000}},
                model="claude-sonnet-4",
            ),
            10000 + generate.DEFAULT_MAX_TOKENS,
        )

    def test_build_request_body_respects_max_completion_tokens_and_anthropic_thinking(self):
        body = generate.build_request_body(
            "o3-mini",
            [{"role": "user", "content": "hi"}],
            {"reasoning_effort": "low", "max_completion_tokens": 2048},
        )
        self.assertNotIn("max_tokens", body)
        self.assertEqual(body["max_completion_tokens"], 2048)

        anth_body = generate.build_request_body(
            "claude-sonnet-4",
            [{"role": "user", "content": "hi"}],
            {"thinking": {"type": "enabled", "budget_tokens": 2048}},
            api="anthropic",
        )
        self.assertNotIn("temperature", anth_body)
        self.assertGreaterEqual(anth_body["max_tokens"], generate.THINKING_MAX_TOKENS)

    def test_generator_call_sends_expanded_max_tokens_for_low_thinking(self):
        captured = []

        def fake_post(url, headers, body):
            captured.append((url, headers, body))
            return {"choices": [{"message": {"content": "收到\n马上看"}}]}

        gen = generate.Generator()
        low_extra = '{"thinking": {"type": "enabled"}, "reasoning_effort": "low"}'
        with patch.object(
            generate, "load_credentials",
            return_value=("https://api.deepseek.com", "sk-test", "deepseek-flash", "env", "openai"),
        ), patch.object(userconfig, "get", side_effect=lambda *names: low_extra if "OPENAI_EXTRA_BODY" in names else ""), \
             patch.object(gen, "_post", side_effect=fake_post):
            raw = gen._call("测试提示")

        self.assertIn("收到", raw)
        self.assertEqual(len(captured), 1)
        body = captured[0][2]
        self.assertEqual(body["thinking"], {"type": "enabled"})
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertEqual(body["max_tokens"], generate.THINKING_LOW_MAX_TOKENS)

    def test_settings_test_connection_uses_expanded_max_tokens_for_thinking(self):
        captured = []

        def fake_http_post(url, headers, body, timeout):
            captured.append(body)
            return {"choices": [{"message": {"content": "连接成功"}}]}

        with patch.object(config, "http_post_json", side_effect=fake_http_post):
            config.test_connection(
                "OPENAI",
                "https://api.deepseek.com",
                "sk-test",
                "deepseek-flash",
                {"thinking": {"type": "enabled"}, "reasoning_effort": "low"},
            )
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["max_tokens"], generate.THINKING_LOW_MAX_TOKENS)
        self.assertEqual(captured[0]["reasoning_effort"], "low")


class RuntimeConfigReloadTests(unittest.TestCase):
    def test_userconfig_reload_picks_up_disk_changes_without_env_shadowing(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "env"
            path.write_text(
                "export OPENAI_API_KEY=sk-old\n"
                "export OPENAI_MODEL=deepseek-chat\n"
                "export OPENAI_EXTRA_BODY='{\"thinking\":{\"type\":\"disabled\"}}'\n"
            )
            with patch.dict(os.environ, {"REAL_ENV_ONLY": "keep", "OPENAI_BASE_URL": "https://env.example.invalid"}, clear=True), \
                 patch.object(userconfig, "_startup_sources", None), \
                 patch.object(userconfig, "_injected_env_keys", set()), \
                 patch.object(userconfig, "_session_overrides", {}), \
                 patch.object(userconfig, "env_files", return_value=[path]), \
                 patch.object(userconfig, "PROJECT_ENV", Path(d) / ".env"):
                userconfig.load()
                self.assertEqual(userconfig.provider("OPENAI")["model"], "deepseek-chat")
                # load() injected OPENAI_MODEL into os.environ, which must NOT shadow later reload()
                self.assertEqual(os.environ.get("OPENAI_MODEL"), "deepseek-chat")
                userconfig.session_override("JEV_HISTORY", "1")
                self.assertEqual(userconfig.get("JEV_HISTORY"), "1")

                # Edit env file on disk
                stamp_before = userconfig.config_stamp()
                config.write_settings(
                    path,
                    path.read_text(),
                    {
                        "OPENAI_API_KEY": "sk-new",
                        "OPENAI_MODEL": "deepseek-flash",
                        "OPENAI_EXTRA_BODY": '{"thinking": {"type": "enabled"}, "reasoning_effort": "low"}',
                        "JEV_HISTORY": "0",
                    },
                )
                stamp_after = userconfig.config_stamp()
                self.assertNotEqual(stamp_before, stamp_after)

                # Before reload(): startup snapshot stays untouched
                self.assertEqual(userconfig.provider("OPENAI")["model"], "deepseek-chat")

                # After reload(): new values take effect, real startup env still wins, session override cleared
                userconfig.reload()
                oai = userconfig.provider("OPENAI")
                self.assertEqual(oai["key"], "sk-new")
                self.assertEqual(oai["model"], "deepseek-flash")
                self.assertEqual(oai["base"], "https://env.example.invalid")
                self.assertEqual(userconfig.get("REAL_ENV_ONLY"), "keep")
                self.assertEqual(userconfig.get("JEV_HISTORY"), "0")
                self.assertEqual(os.environ.get("OPENAI_MODEL"), "deepseek-flash")

                # Clearing a key removes its previously injected os.environ copy
                config.write_settings(path, path.read_text(), {"OPENAI_EXTRA_BODY": ""})
                userconfig.reload()
                self.assertEqual(userconfig.get("OPENAI_EXTRA_BODY"), "")
                self.assertNotIn("OPENAI_EXTRA_BODY", os.environ)

    def test_hud_reload_config_refreshes_generator_judge_tones_and_preserves_loaded_local(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "env"
            path.write_text(
                "export OPENAI_API_KEY=sk-first\n"
                "export OPENAI_BASE_URL=https://api.deepseek.com\n"
                "export OPENAI_MODEL=deepseek-chat\n"
                "export JEV_CANDIDATES_PER_TONE=2\n"
                "export JEV_HISTORY=0\n"
                "export JEV_CONTEXT_MESSAGES=15\n"
            )
            with patch.dict(os.environ, {}, clear=True), \
                 patch.object(userconfig, "_startup_sources", None), \
                 patch.object(userconfig, "_injected_env_keys", set()), \
                 patch.object(userconfig, "_session_overrides", {}), \
                 patch.object(userconfig, "env_files", return_value=[path]), \
                 patch.object(userconfig, "PROJECT_ENV", Path(d) / ".env"), \
                 patch.object(hud, "_log"):
                userconfig.load()
                styles.reload()
                self.addCleanup(styles.reload)

                # Simulate an already-loaded local Judge so we can verify its weights are preserved
                loaded_local = object.__new__(judge.Judge)
                loaded_local._loaded = True
                loaded_local.repo = "Mapika/decider-2b"

                ctrl = Mock()
                ctrl._reload_lock = threading.Lock()
                ctrl._context_lock = threading.RLock()
                ctrl.judge = loaded_local
                ctrl.generator = generate.Generator()
                ctrl.history_enabled = False
                ctrl.context_limit = 15
                ctrl._chat_title = ""
                ctrl._last_full = None
                ctrl._reply_epoch = 3
                ctrl._gen_epoch = 5
                ctrl._tones_for_chat = lambda _t: styles.default_slots()
                ctrl._rebuild_judge = lambda: hud.HudController._rebuild_judge(ctrl)

                # Update env: switch to DeepSeek Flash low thinking, enable Jev cloud judge, change candidate count & history
                config.write_settings(
                    path,
                    path.read_text(),
                    {
                        "OPENAI_MODEL": "deepseek-flash",
                        "OPENAI_EXTRA_BODY": '{"thinking": {"type": "enabled"}, "reasoning_effort": "low"}',
                        "TYPESAFE_API_KEY": "ts-key",
                        "TYPESAFE_MODEL": "jev-latest",
                        "JEV_CANDIDATES_PER_TONE": "3",
                        "JEV_HISTORY": "1",
                        "JEV_CONTEXT_MESSAGES": "30",
                    },
                )

                summary = hud.HudController.reload_config(ctrl, reason="manual")
                self.assertEqual(summary["model"], "deepseek-flash（思考开）")
                self.assertTrue(summary["per_tone_changed"])
                self.assertFalse(summary["need_warm"])
                self.assertEqual(styles.PER_TONE, 3)
                self.assertTrue(ctrl.history_enabled)
                self.assertEqual(ctrl.context_limit, 30)
                self.assertEqual(ctrl._reply_epoch, 4)
                self.assertEqual(ctrl._gen_epoch, 6)
                ctrl._clear_prework.assert_called_once()
                # Judge switched to FallbackJudge and preserved the loaded local Judge instance
                self.assertIsInstance(ctrl.judge, judge.FallbackJudge)
                self.assertIs(ctrl.judge.local, loaded_local)
                self.assertEqual(ctrl.judge.primary.key, "ts-key")
                # Generator has fresh credentials
                self.assertEqual(ctrl.generator._creds_or_load()[2], "deepseek-flash")

                # Removing TYPESAFE_API_KEY switches back to the preserved local Judge without re-warming
                config.write_settings(path, path.read_text(), {"TYPESAFE_API_KEY": ""})
                summary2 = hud.HudController.reload_config(ctrl, reason="auto")
                self.assertIs(ctrl.judge, loaded_local)
                self.assertFalse(summary2["need_warm"])

    def test_maybe_auto_reload_config_triggers_only_when_stamp_changes(self):
        ctrl = Mock()
        ctrl._config_watch_enabled = True
        ctrl._next_config_check_ts = 0.0
        ctrl._reloading_config = False
        ctrl._config_stamp = (("env", 100, 10),)

        with patch.object(userconfig, "config_stamp", return_value=(("env", 100, 10),)):
            hud.HudController._maybe_auto_reload_config(ctrl)
        ctrl._start_config_reload.assert_not_called()

        # Advance past watch interval and change stamp
        ctrl._next_config_check_ts = 0.0
        with patch.object(userconfig, "config_stamp", return_value=(("env", 200, 25),)):
            hud.HudController._maybe_auto_reload_config(ctrl)
        ctrl._start_config_reload.assert_called_once_with(reason="auto")
        self.assertEqual(ctrl._config_stamp, (("env", 200, 25),))

    def test_javi_paths_fall_back_and_migrate_from_legacy_jev_jarvis(self):
        import chat_context
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "home"
            legacy_env = home / ".config/jev-jarvis/env"
            legacy_env.parent.mkdir(parents=True)
            legacy_env.write_text("export OPENAI_API_KEY=sk-legacy\nexport OPENAI_MODEL=legacy-model\n")
            legacy_conv = home / "Library/Application Support/jev-jarvis/conversations.json"
            legacy_conv.parent.mkdir(parents=True)
            legacy_conv.write_text(json.dumps({"老板": {"background": "重要背景", "messages": [], "breaks": []}}))

            with patch.dict(os.environ, {}, clear=True), \
                 patch.object(Path, "home", return_value=home), \
                 patch.object(userconfig, "_startup_sources", None), \
                 patch.object(userconfig, "_injected_env_keys", set()), \
                 patch.object(userconfig, "_session_overrides", {}), \
                 patch.object(userconfig, "PROJECT_ENV", Path(d) / ".env"):
                userconfig.load()
                self.assertEqual(userconfig.provider("OPENAI")["model"], "legacy-model")

                new_env = home / ".config/javi/env"
                new_env.parent.mkdir(parents=True)
                new_env.write_text("export OPENAI_API_KEY=sk-javi\nexport OPENAI_MODEL=deepseek-flash\n")
                userconfig.reload()
                self.assertEqual(userconfig.provider("OPENAI")["model"], "deepseek-flash")

                convs = chat_context.Conversations()
                expected_conv = home / "Library/Application Support/javi/conversations.json"
                self.assertEqual(convs.path, expected_conv)
                self.assertTrue(expected_conv.is_file())
                self.assertEqual(expected_conv.stat().st_mode & 0o777, 0o600)
                self.assertEqual(convs.background("老板"), "重要背景")


if __name__ == "__main__":
    unittest.main()
