"""Offline settings invariants. No windows, workspace queries or provider requests."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import userconfig

# styles resolves preferences at import time.
with patch.object(userconfig, "_startup_sources", []):
    import settings
    import perception
    from apps import registry


class SettingsInvariants(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(userconfig, "_startup_sources", []))
        self.enterContext(patch.object(userconfig, "_session_overrides", {}))
        c = self.controller = settings.SettingsController.alloc().init()
        c.path = Path(directory.name) / "env"
        c.initial = {}
        c.busy = False
        c.hud = None
        c.refresh_source_banners = Mock()
        c.refresh_offline_section = Mock()
        c.set_status = Mock()
        c.fields = {}
        for prefix in settings.config.PREFIXES:
            c.fields[prefix] = {}
            for name in settings.config.FIELDS:
                field = Mock()
                field.setStringValue_.side_effect = lambda text, f=field: setattr(f.stringValue, "return_value", text)
                c.fields[prefix][name] = field
        c.history_switch = Mock()
        c.context_count = Mock()
        c.candidate_count = Mock()
        for control in (c.history_switch, c.context_count, c.candidate_count):
            control.isEnabled.return_value = False

    def test_concurrent_settings_writers_cannot_both_commit_the_same_snapshot(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        path = self.controller.path
        original = 'OTHER=untouched\n'
        path.write_text(original)
        mkstemp = tempfile.mkstemp
        barrier = Barrier(2)

        def stage(*args, **kwargs):
            barrier.wait(timeout=4)
            return mkstemp(*args, **kwargs)

        def save(field):
            try:
                return settings.config.write_settings(path, original, {field: '1'})
            except ValueError as exc:
                self.assertIn('修改', str(exc))
                return None

        fields = ('JEV_CANDIDATES_PER_TONE', 'JEV_HISTORY')
        with patch.object(tempfile, 'mkstemp', stage), ThreadPoolExecutor(2) as workers:
            results = list(workers.map(save, fields))
        self.assertEqual(results.count(None), 1)
        winner = path.read_text()
        self.assertIn(winner, results)
        settings.config.write_settings(path, winner, {fields[results.index(None)]: '1'})
        self.assertEqual(userconfig.parse_env_file(path), {'OTHER': 'untouched', **dict.fromkeys(fields, '1')})
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_external_edit_between_read_and_parse_never_mixes_snapshots(self):
        c = self.controller
        old = "OPENAI_MODEL=old\n"
        new = "OPENAI_MODEL=new\n"
        c.path.write_text(old)

        def read_then_replace(path):
            text = path.read_text()
            path.write_text(new)
            return text

        with patch.object(settings.config, "read_document", side_effect=read_then_replace):
            c._reload_form_from_disk()
        self.assertEqual(c.initial["OPENAI_MODEL"], "old")
        with self.assertRaises(ValueError):
            c._save_document({"OPENAI_MODEL": "draft"})
        self.assertEqual(c.path.read_text(), new)
        self.assertEqual(c.original, old)
        self.assertEqual(c.file_values, {"OPENAI_MODEL": "old"})

    def test_reload_and_save_round_trip_preserves_unedited_shell_keys(self):
        c = self.controller
        c.window = Mock()
        c.refresh_contexts = Mock()
        c.changed_backgrounds = Mock(return_value={})
        c.hud = Mock()
        self.enterContext(patch.object(userconfig, "config_stamp", return_value=()))
        field = c.fields["OPENAI"]["API_KEY"]
        for raw, displayed in [("$(lookup)", ""), ("literal", "literal"), ("`lookup`", "")]:
            with self.subTest(raw=raw):
                line = f"export OPENAI_API_KEY='{raw}' # keep\n"
                c.path.write_text(line)
                c._reload_form_from_disk()
                self.assertEqual(field.stringValue(), displayed)
                self.assertEqual(bool(field.setToolTip_.call_args.args[0]), not displayed)
                self.assertEqual(c.changed(), {})
                model = c.fields["OPENAI"]["MODEL"]
                model.setStringValue_("new model")
                c.saveSettings_(None)
                self.assertTrue(c.path.read_text().startswith(line))
                self.assertEqual(c.file_values, userconfig.parse_env_file(c.path))
                self.assertEqual(set(c.file_values), {"OPENAI_API_KEY", "OPENAI_MODEL", "OPENAI_BASE_URL"})
                self.assertEqual(c.changed(), {})

    def test_auto_reload_preserves_drafts_and_refreshes_banners_once(self):
        c = self.controller
        c._reload_form_from_disk()
        model = c.fields["OPENAI"]["MODEL"]
        c.path.write_text("OPENAI_MODEL=external\n")
        for busy, draft in [(True, ""), (False, "draft"), (False, "")]:
            c.busy = busy
            model.setStringValue_(draft)
            c.refresh_source_banners.reset_mock()
            c.refresh_offline_section.reset_mock()
            c.on_runtime_config_reloaded({"reason": "auto"})
            c.refresh_source_banners.assert_called_once_with()
            c.refresh_offline_section.assert_called_once_with()
            self.assertEqual(model.stringValue(), draft if busy or draft else "external")
        self.assertEqual(c.changed(), {})

    def test_prompt_lock_does_not_freeze_default_slots(self):
        c = self.controller
        c.tone_env_locked = True
        c.tone_prompt_drafts = {}
        c._refresh_tone_pickers = Mock()
        defaults = list(settings.styles.BUILTIN)[:3]
        with patch.object(settings.styles, "default_slots", return_value=defaults):
            c._reload_form_from_disk()
        self.assertEqual(c.initial[settings.styles.DEFAULT_SLOTS_VAR], settings.styles.format_default_slots(defaults))
        self.assertEqual(c._refresh_tone_pickers.call_args.kwargs["default_slots"], defaults)
        self.assertIsNot(c.tone_prompt_initial, c.tone_prompt_drafts)

    def test_floating_window_keeps_delegate_level_and_selected_background(self):
        ui = settings.ui_style
        with patch.object(ui, "A") as kit:
            kit.NSFloatingWindowLevel = 7
            for palette in (ui.PALETTE, ui.SOLID_PALETTE):
                window, view = ui.make_floating_window(self.controller, "test", 760, 700, palette=palette)
                window.setDelegate_.assert_called_with(self.controller)
                window.setLevel_.assert_called_with(8)
                window.setReleasedWhenClosed_.assert_called_with(False)
                window.setContentView_.assert_called_with(view)
                view.layer().setBackgroundColor_.assert_called_with(palette["bg"].CGColor())

    def test_frontmost_identity_is_tri_state_and_independent_of_enabled_apps(self):
        cases = [(None, None), (("com.tencent.xinWeChat", ""), True),
                 (("", "微信"), True), (("", "WeChat Helper"), False)]
        with patch.object(registry, "enabled_apps", side_effect=AssertionError):
            for identity, expected in cases:
                with patch.object(registry, "_frontmost", return_value=identity):
                    self.assertIs(perception.frontmost_app_is_wechat(), expected)


if __name__ == "__main__":
    unittest.main()
