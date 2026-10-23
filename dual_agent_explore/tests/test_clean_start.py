import contextlib
import io
import shlex
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from android_env.proto import adb_pb2
from android_world.utils import app_snapshot
from GUITestBench.app_environment import AppEnvironmentManager, AppState
from GUITestBench.app_registry import AppType
from GUITestBench.mobile_env import AppInstallerMixin, DatabaseHandlerMixin


def response(output='Success', ok=True):
    return adb_pb2.AdbResponse(status=adb_pb2.AdbResponse.OK if ok else adb_pb2.AdbResponse.ADB_ERROR,
                              generic=adb_pb2.AdbResponse.GenericResponse(output=output.encode()))


class CleanStartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.database = self.root / 'broccoli.db'
        self.baseline = self.root / 'baseline.db'
        self.preferences = {'old_setting': True}
        self.commands = []
        self.manager = AppEnvironmentManager.__new__(AppEnvironmentManager)
        self.manager.env = SimpleNamespace(controller=object())
        self.manager.state_file = self.root / 'states.json'
        self.manager._app_states = {'broccoli': AppState('broccoli', True, True, True)}
        self.manager._current_multi_version_apps = {}
        self.info = SimpleNamespace(app_type=AppType.SINGLE_VERSION, package_name='com.flauschcode.broccoli',
                                    requires_permission=True, requires_database=True, base_name='broccoli')
        self.manager.registry = SimpleNamespace(get_app=lambda name: self.info)
        self.manager.install_app = Mock(return_value=True)
        self.manager.open_app = Mock(side_effect=self.open_app)
        self.manager.request_permission = Mock(return_value=True)
        self.manager.restore_snapshot = Mock(return_value=True)
        self.manager.save_snapshot = Mock(side_effect=lambda name: bool(shutil.copyfile(self.database, self.baseline)))
        self.manager._database_handler = DatabaseHandlerMixin(self.manager.env)
        self.preset = [{'title': "Chef's $5 $(literal) `recipe`", 'description': 'line 1\nline 2', 'favorite': 1},
                       {'title': '预置菜谱', 'ingredients': 'rice'}]
        self.open_app('broccoli')
        self.insert_old_data()
        self.adb = patch('GUITestBench.mobile_env.adb_utils.issue_generic_request', side_effect=self.adb_request).start()
        self.addCleanup(patch.stopall)
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def open_app(self, name):
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.executescript('CREATE TABLE IF NOT EXISTS recipes (recipeId INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, '
                             'description TEXT, servings TEXT, preparationTime TEXT, source TEXT, ingredients TEXT, '
                             'directions TEXT, favorite INTEGER, imageName TEXT); '
                             'CREATE TABLE IF NOT EXISTS categories (categoryId INTEGER PRIMARY KEY, name TEXT); '
                             'CREATE TABLE IF NOT EXISTS recipes_with_categories (recipeId INTEGER, categoryId INTEGER, '
                             'FOREIGN KEY(recipeId) REFERENCES recipes(recipeId) ON DELETE CASCADE, '
                             'FOREIGN KEY(categoryId) REFERENCES categories(categoryId) ON DELETE CASCADE); '
                             'CREATE INDEX IF NOT EXISTS recipe_category_index ON recipes_with_categories(recipeId); '
                             'CREATE TABLE IF NOT EXISTS room_master_table (id INTEGER PRIMARY KEY, identity_hash TEXT); '
                             'CREATE TABLE IF NOT EXISTS android_metadata (locale TEXT); '
                             # The host SQLite lacks FTS4; mirror its content-sync
                             # triggers here and check real FTS4 on Android.
                             'CREATE TABLE IF NOT EXISTS recipes_fts (docid INTEGER PRIMARY KEY, title TEXT); '
                             'CREATE TRIGGER IF NOT EXISTS recipe_search_delete BEFORE DELETE ON recipes BEGIN '
                             'DELETE FROM recipes_fts WHERE docid=OLD.rowid; END; '
                             'CREATE TRIGGER IF NOT EXISTS recipe_search_insert AFTER INSERT ON recipes BEGIN '
                             'INSERT INTO recipes_fts(docid,title) VALUES(NEW.rowid,NEW.title); END;')

    def insert_old_data(self):
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO recipes(title) VALUES ('Explorer Test Recipe')")
            db.execute("INSERT INTO categories(name) VALUES ('Brunch Deluxe')")
            db.execute('INSERT INTO recipes_with_categories SELECT MAX(recipeId), MAX(categoryId) '
                       'FROM recipes, categories')

    def rows(self, database=None):
        with contextlib.closing(sqlite3.connect(database or self.database)) as db, db:
            return db.execute('SELECT title FROM recipes ORDER BY title').fetchall(), db.execute(
                'SELECT name FROM categories ORDER BY name').fetchall()

    def adb_request(self, args, controller, **kwargs):
        self.commands.append(args)
        if args[:3] == ['shell', 'pm', 'clear']:
            self.database.unlink()
            self.preferences.clear()
            return response()
        if args[:3] == ['shell', 'am', 'force-stop']:
            return response()
        command = shlex.split(args[1])
        self.assertEqual(command[:2], ['sqlite3', '-bail'])
        sql = command[-1]
        try:
            with contextlib.closing(sqlite3.connect(self.database)) as db, db:
                if sql.startswith('BEGIN'):
                    db.executescript(sql)
                    return response('')
                rows = db.execute(sql).fetchall()
                return response('\n'.join(str(row[0]) for row in rows))
        except sqlite3.Error as exc:
            return response(str(exc), ok=False)

    def test_two_experiments_clear_rows_and_preserve_schema_metadata_and_settings(self):
        expected = (sorted((recipe['title'],) for recipe in self.preset), [])
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO room_master_table VALUES (42, 'schema-hash')")
            db.execute("INSERT INTO android_metadata VALUES ('en_US')")
            schema = db.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
        for _ in range(2):
            self.assertTrue(self.manager.prepare_environment('broccoli', self.preset))
            self.assertEqual(self.rows(), expected)
            self.assertEqual(self.rows(self.baseline), expected)
            self.assertEqual(self.preferences, {'old_setting': True})
            with contextlib.closing(sqlite3.connect(self.database)) as db:
                self.assertEqual(db.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall(), schema)
                self.assertEqual(db.execute('SELECT * FROM room_master_table').fetchall(), [(42, 'schema-hash')])
                self.assertEqual(db.execute('SELECT * FROM android_metadata').fetchall(), [('en_US',)])
                self.assertEqual(db.execute('SELECT * FROM recipes_with_categories').fetchall(), [])
                self.assertEqual(db.execute("SELECT title FROM recipes_fts WHERE title LIKE 'Explorer%'").fetchall(), [])
                self.assertEqual(db.execute("SELECT title FROM recipes_fts WHERE title LIKE 'Chef%'").fetchall(),
                                 [(self.preset[0]['title'],)])
            self.assertTrue(self.manager.is_app_ready('broccoli'))
            # Changes persist during this experiment until the next prepare call.
            self.insert_old_data()
            self.preferences['old_setting'] = True
            self.assertIn(('Explorer Test Recipe',), self.rows()[0])
            self.assertIn(('Brunch Deluxe',), self.rows()[1])
        self.manager.restore_snapshot.assert_not_called()
        self.assertEqual(self.manager.save_snapshot.call_count, 2)
        self.assertFalse(any(args[:3] == ['shell', 'pm', 'clear'] for args in self.commands))

    def test_failures_stop_initialization_and_invalidate_previous_baseline(self):
        for stage in ('install', 'stop', 'open', 'permission', 'preset', 'snapshot'):
            with self.subTest(stage=stage):
                self.manager.install_app.reset_mock(return_value=True)
                self.manager.install_app.return_value = True
                self.manager.open_app.reset_mock()
                self.manager.open_app.side_effect = self.open_app
                self.manager.request_permission.return_value = True
                self.manager.save_snapshot.reset_mock()
                self.manager.save_snapshot.side_effect = lambda name: bool(shutil.copyfile(self.database, self.baseline))
                self.adb.side_effect = self.adb_request
                self.manager._app_states['broccoli'] = AppState('broccoli', True, True, True)
                if not self.database.exists():
                    self.open_app('broccoli')
                if stage == 'install':
                    self.manager.install_app.return_value = False
                elif stage == 'stop':
                    self.adb.side_effect = lambda *a, **kw: response('Failed', ok=False)
                elif stage == 'open':
                    self.manager.open_app.side_effect = RuntimeError('launch failed')
                elif stage == 'permission':
                    self.manager.request_permission.return_value = False
                elif stage == 'snapshot':
                    self.manager.save_snapshot.side_effect = None
                    self.manager.save_snapshot.return_value = False
                with patch.object(self.manager, 'setup_precondition', return_value=stage != 'preset'):
                    self.assertFalse(self.manager.prepare_environment('broccoli', self.preset))
                self.assertFalse(self.manager.is_app_ready('broccoli'))
                self.assertFalse(self.manager._get_app_state('broccoli').has_snapshot)
                if stage != 'snapshot':
                    self.manager.save_snapshot.assert_not_called()

    def test_sql_failure_cannot_be_reported_as_success_or_save_a_baseline(self):
        original = self.adb_request
        def fail_sql(args, *a, **kw):
            if len(args) == 2 and args[1].startswith('sqlite3'):
                return response('Error: database is locked', ok=False)
            return original(args, *a, **kw)
        self.adb.side_effect = fail_sql
        self.assertFalse(self.manager.prepare_environment('broccoli', self.preset))
        self.manager.save_snapshot.assert_not_called()
        self.assertFalse(self.manager.is_app_ready('broccoli'))

    def test_successful_sql_with_wrong_saved_rows_is_rejected(self):
        original = self.adb_request
        self.adb.side_effect = lambda args, *a, **kw: response('') if 'hex(title)' in args[-1] else original(args, *a, **kw)
        self.assertFalse(self.manager.setup_precondition('broccoli', self.preset))

    def test_waits_for_application_to_create_recipes_table(self):
        original = self.adb_request
        pending = [True, True]
        def delayed_schema(args, *a, **kw):
            if 'SELECT name FROM sqlite_master' in args[-1] and pending:
                pending.pop()
                return response('')
            return original(args, *a, **kw)
        self.adb.side_effect = delayed_schema
        with patch('GUITestBench.mobile_env.time.sleep') as sleep:
            self.assertTrue(self.manager.prepare_environment('broccoli', self.preset))
        self.assertEqual(sleep.call_count, 2)

    def test_missing_table_times_out_without_deleting_existing_data(self):
        before = self.rows()
        original = self.adb_request
        self.adb.side_effect = lambda args, *a, **kw: response('categories') if 'SELECT name FROM sqlite_master' in args[-1] else original(args, *a, **kw)
        with patch('GUITestBench.mobile_env.time.sleep'):
            self.assertFalse(self.manager.prepare_environment('broccoli', self.preset))
        self.assertEqual(self.rows(), before)
        self.manager.save_snapshot.assert_not_called()

    def test_no_presets_still_clears_business_rows(self):
        self.assertTrue(self.manager.prepare_environment('broccoli'))
        self.assertEqual(self.rows(), ([], []))

    def test_other_app_still_checks_package_clear_result(self):
        self.info.package_name = 'org.tasks'
        self.info.requires_database = False
        self.assertTrue(self.manager.prepare_environment('tasks'))
        self.assertIn(['shell', 'pm', 'clear', 'org.tasks'], self.commands)
        for result in (response('Failed'), response('Failed', ok=False)):
            with self.subTest(output=result.generic.output, status=result.status):
                self.adb.side_effect = lambda args, *a, **kw: result if args[:3] == ['shell', 'pm', 'clear'] else response()
                self.assertFalse(self.manager.prepare_environment('tasks'))

    def test_sql_error_rolls_back_deletion_instead_of_leaving_partial_presets(self):
        before = self.rows()
        # A rejected preset after DELETE must roll back all business tables.
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("CREATE TRIGGER reject_preset BEFORE INSERT ON recipes BEGIN "
                             "SELECT RAISE(ABORT, 'preset rejected'); END;")
        self.assertFalse(self.manager.setup_precondition('broccoli', self.preset))
        self.assertEqual(self.rows(), before)
        with contextlib.closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM recipes_with_categories').fetchone()[0], 1)

    def test_failed_multi_version_cleanup_stops_before_initializing_new_version(self):
        self.info.app_type = AppType.MULTI_VERSION
        self.manager._current_multi_version_apps['broccoli'] = 'previous-version'
        with patch.object(self.manager, '_cleanup_multi_version_app', return_value=False):
            self.assertFalse(self.manager.prepare_environment('broccoli', self.preset))
        self.manager.install_app.assert_not_called()
        self.manager.save_snapshot.assert_not_called()

    def test_legacy_snapshot_restoration_requires_explicit_opt_out(self):
        self.assertTrue(self.manager.prepare_environment('broccoli', self.preset, clean_start=False))
        self.manager.restore_snapshot.assert_called_once_with('broccoli')
        self.manager.install_app.assert_not_called()


class BaselineFailureTests(unittest.TestCase):
    def test_snapshot_clear_failure_never_merges_directories(self):
        for operation in (app_snapshot.save_snapshot, app_snapshot.restore_snapshot):
            with self.subTest(operation=operation.__name__), \
                 patch.object(app_snapshot, '_snapshot_path', return_value='/snapshot'), \
                 patch.object(app_snapshot, '_app_data_path', return_value='/app-data'), \
                 patch.object(app_snapshot.adb_utils, 'close_app'), \
                 patch.object(app_snapshot.file_utils, 'check_directory_exists', return_value=True), \
                 patch.object(app_snapshot.file_utils, 'clear_directory', side_effect=RuntimeError('clear failed')), \
                 patch.object(app_snapshot.file_utils, 'copy_dir') as copy:
                with self.assertRaisesRegex(RuntimeError, 'clear failed'):
                    operation('broccoli', object())
                copy.assert_not_called()

    def test_failed_apk_install_status_and_missing_confirmation_are_rejected(self):
        installer = AppInstallerMixin(SimpleNamespace(controller=object()))
        installer.find_apk_path = lambda name: 'broccoli.apk'
        for result in (response('INSTALL_FAILED', ok=False), response('Failure [INSTALL_FAILED]')):
            with self.subTest(output=result.generic.output), \
                 patch('GUITestBench.mobile_env.adb_utils.issue_generic_request', return_value=result), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(installer.install_apk('broccoli'))
