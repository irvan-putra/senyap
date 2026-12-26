"""Offline tests for the CFFI package's Account, with a stand-in capi."""

import itertools
import unittest
from unittest import mock

from cffi_stub import install as _install_capi_stub

_install_capi_stub()

from deltachat import const  # noqa: E402
from deltachat.account import Account  # noqa: E402
from deltachat.capi import ffi, lib  # noqa: E402
from deltachat.chat import Chat  # noqa: E402
from deltachat.contact import Contact  # noqa: E402
from deltachat.message import Message  # noqa: E402


def make_account():
    """An Account built against the stand-in, with its event thread patched out."""
    lib.reset_mock()
    lib.dc_context_new.return_value = ffi.CData()
    lib.dc_get_config.return_value = ffi.CData()
    ffi.string.return_value = b"sys.config_keys"
    with mock.patch("deltachat.events.EventThread"):
        account = Account("db.sqlite", logging=False)
    account.add_account_plugin = mock.Mock()
    account.remove_account_plugin = mock.Mock()
    return account


class AccountBasics(unittest.TestCase):
    def setUp(self):
        self.account = make_account()

    def test_repr(self):
        self.assertIn("db.sqlite", repr(self.account))

    def test_logging_flag(self):
        self.account.log("quiet")
        self.account.enable_logging()
        self.account.log("loud")
        self.assertTrue(self.account._logging)
        self.account.disable_logging()
        self.assertFalse(self.account._logging)

    def test_config_key_check(self):
        self.account._configkeys = ["displayname", "sys.config_keys"]
        self.assertIsNone(self.account._check_config_key("displayname"))
        with self.assertRaises(KeyError):
            self.account._check_config_key("nope")

    def test_set_config_values(self):
        self.account._configkeys = ["displayname", "selfavatar", "bot"]
        self.account.set_config("displayname", "Alice")
        lib.dc_set_config.assert_called_with(self.account._dc_context, b"displayname", b"Alice")
        self.account.set_config("bot", True)
        lib.dc_set_config.assert_called_with(self.account._dc_context, b"bot", b"1")
        self.account.set_config("selfavatar", None)
        self.assertIs(lib.dc_set_config.call_args[0][2], ffi.NULL)

    def test_set_config_refuses_an_unknown_key(self):
        self.account._configkeys = []
        with self.assertRaises(KeyError):
            self.account.set_config("nope", "x")

    def test_get_config(self):
        self.account._configkeys = ["displayname"]
        ffi.string.return_value = b"Alice"
        self.assertEqual(self.account.get_config("displayname"), "Alice")
        lib.dc_get_config.return_value = ffi.NULL
        with self.assertRaises(AssertionError):
            self.account.get_config("displayname")

    def test_update_config(self):
        self.account._configkeys = ["a", "b"]
        self.account.update_config({"a": "1", "b": "2"})
        self.assertEqual(lib.dc_set_config.call_count, 2)

    def test_flags(self):
        lib.dc_is_configured.return_value = 1
        lib.dc_context_is_open.return_value = 0
        self.assertTrue(self.account.is_configured())
        self.assertFalse(self.account.is_open())
        lib.dc_is_configured.return_value = 0
        with self.assertRaises(ValueError):
            self.account.check_is_configured()

    def test_avatar(self):
        self.account._configkeys = ["selfavatar"]
        self.account.set_avatar(None)
        with mock.patch("os.path.exists", return_value=True):
            self.account.set_avatar("/tmp/a.png")
        with self.assertRaises(AssertionError):
            self.account.set_avatar("/nonexistent.png")

    def test_blobdir_and_backupfile(self):
        ffi.string.return_value = b"/tmp/blobs"
        self.assertEqual(self.account.get_blobdir(), "/tmp/blobs")
        lib.dc_imex_has_backup.return_value = ffi.CData()
        self.assertEqual(self.account.get_latest_backupfile("/tmp"), "/tmp/blobs")
        lib.dc_imex_has_backup.return_value = ffi.NULL
        self.assertIsNone(self.account.get_latest_backupfile("/tmp"))

    def test_open(self):
        lib.dc_context_open.return_value = 1
        self.assertTrue(self.account.open())
        self.assertTrue(self.account.open("passphrase"))

    def test_set_stock_translation(self):
        lib.dc_set_stock_translation.return_value = 1
        self.account.set_stock_translation(1, "text")
        lib.dc_set_stock_translation.return_value = 0
        with self.assertRaises(ValueError):
            self.account.set_stock_translation(1, "text")

    def test_stop_ongoing_and_connectivity(self):
        lib.dc_get_connectivity.return_value = "connectivity-connected"
        ffi.string.return_value = b"<html/>"
        self.account.stop_ongoing()
        self.assertEqual(self.account.get_connectivity(), "connectivity-connected")
        self.assertEqual(self.account.get_connectivity_html(), "<html/>")

    def test_plugins(self):
        plugin = object()
        self.account._pm = mock.MagicMock()
        self.assertIs(
            Account.add_account_plugin(self.account, plugin, name="p"), plugin
        )
        self.account._pm.has_plugin.return_value = True
        Account.add_account_plugin(self.account, plugin, name="p")
        self.account._pm.unregister.assert_called_with(name="p")
        Account.remove_account_plugin(self.account, plugin)
        with self.account.temp_plugin(plugin) as registered:
            self.assertIs(registered, plugin)
        self.assertEqual(self.account._pm.register.call_count, 3)

    def test_info_and_dump(self):
        with mock.patch(
            "deltachat.account.get_dc_info_as_dict", return_value={"a": "b"}
        ):
            self.assertEqual(self.account.get_info(), {"a": "b"})
            self.account._configkeys = ["displayname"]
            ffi.string.return_value = b"name"
            import io

            out = io.StringIO()
            self.account.dump_account_info(out)
            self.assertIn("A=b", out.getvalue())

    def test_dump_wraps_a_long_entry(self):
        import io

        with mock.patch(
            "deltachat.account.get_dc_info_as_dict", return_value={"k": "v" * 100}
        ):
            self.account._configkeys = ["displayname"]
            ffi.string.return_value = b"name"
            out = io.StringIO()
            self.account.dump_account_info(out)
        self.assertIn("K=", out.getvalue())


class Contacts(unittest.TestCase):
    def setUp(self):
        self.account = make_account()
        lib.dc_create_contact.return_value = 5

    def test_self_contact(self):
        self.assertEqual(self.account.get_self_contact().id, const.DC_CONTACT_ID_SELF)

    def test_create_contact_from_address_and_name(self):
        contact = self.account.create_contact("Alice <alice@example.org>")
        self.assertEqual(contact.id, 5)
        lib.dc_create_contact.assert_called_with(
            self.account._dc_context, b"Alice", b"alice@example.org"
        )

    def test_create_contact_from_contact(self):
        ffi.string.return_value = b"alice@example.org"
        contact = Contact(self.account, 6)
        self.account.create_contact(contact)
        lib.dc_create_contact.assert_called_with(
            self.account._dc_context, b"alice@example.org", b"alice@example.org"
        )

    def test_create_contact_from_account(self):
        other = make_account()
        other.is_configured = mock.Mock(return_value=True)
        other.get_self_contact = mock.Mock()
        other.get_self_contact.return_value.make_vcard.return_value = "BEGIN:VCARD"
        lib.dc_array_get_cnt.return_value = 1
        lib.dc_array_get_id.side_effect = [7]
        contact = self.account.create_contact(other)
        self.assertEqual(contact.id, 7)

    def test_create_contact_from_unconfigured_account(self):
        other = make_account()
        other.is_configured = mock.Mock(return_value=False)
        with self.assertRaises(ValueError):
            self.account.create_contact(other)

    def test_get_contact(self):
        contact = Contact(self.account, 6)
        self.assertIs(self.account.get_contact(contact), contact)
        lib.dc_lookup_contact_id_by_addr.return_value = 6
        self.assertEqual(self.account.get_contact("a@b").id, 6)

    def test_contact_addr_and_name_errors(self):
        other = make_account()
        with self.assertRaises(ValueError):
            self.account.get_contact_addr_and_name(other)
        with self.assertRaises(TypeError):
            self.account.get_contact_addr_and_name(42)

    def test_delete_contact(self):
        lib.dc_delete_contact.return_value = 1
        with mock.patch.object(lib, "DC_CHAT_ID_LAST_SPECIAL", 0):
            contact = Contact(self.account, 5)
            self.assertTrue(self.account.delete_contact(contact))

    def test_contact_by_addr_and_id(self):
        lib.dc_lookup_contact_id_by_addr.return_value = 6
        self.assertEqual(self.account.get_contact_by_addr("a@b").id, 6)
        lib.dc_lookup_contact_id_by_addr.return_value = 0
        self.assertIsNone(self.account.get_contact_by_addr("a@b"))
        self.assertEqual(self.account.get_contact_by_id(9).id, 9)

    def test_lists(self):
        lib.dc_array_get_cnt.return_value = 2
        lib.dc_array_get_id.side_effect = itertools.count(1)
        self.assertEqual(len(self.account.get_blocked_contacts()), 2)
        self.assertEqual(len(self.account.get_contacts(with_self=True)), 2)
        lib.dc_get_contacts.assert_called_with(self.account._dc_context, const.DC_GCL_ADD_SELF, ffi.NULL)
        self.assertEqual(len(self.account.import_vcard("BEGIN:VCARD")), 2)

    def test_fresh_messages(self):
        lib.dc_array_get_cnt.return_value = 1
        lib.dc_array_get_id.side_effect = [4]
        lib.dc_get_msg.return_value = ffi.CData()
        lib.dc_msg_get_id.return_value = 4
        self.assertEqual(len(list(self.account.get_fresh_messages())), 1)


class Chats(unittest.TestCase):
    def setUp(self):
        self.account = make_account()
        lib.dc_create_contact.return_value = 5
        lib.dc_create_group_chat.return_value = 8
        lib.dc_get_chat.return_value = ffi.CData()
        lib.dc_msg_get_id.return_value = 4

    def test_create_group_chat(self):
        chat = self.account.create_group_chat("group")
        self.assertEqual(chat.id, 8)
        lib.dc_create_group_chat.assert_called_with(self.account._dc_context, 0, b"group")

    def test_create_group_chat_with_contacts(self):
        contact = Contact(self.account, 5)
        lib.dc_add_contact_to_chat.return_value = 1
        with mock.patch.object(Chat, "add_contact") as add:
            self.account.create_group_chat("group", [contact])
        add.assert_called_once_with(contact)

    def test_get_chats(self):
        lib.dc_chatlist_get_cnt.return_value = 2
        lib.dc_chatlist_get_chat_id.side_effect = [1, 2]
        self.assertEqual([chat.id for chat in self.account.get_chats()], [1, 2])

    def test_get_chat_by_id(self):
        self.assertEqual(self.account.get_chat_by_id(3).id, 3)
        lib.dc_get_chat.return_value = ffi.NULL
        with self.assertRaises(ValueError):
            self.account.get_chat_by_id(3)

    def test_device_chat_and_message_by_id(self):
        lib.dc_create_chat_by_contact_id.return_value = 4
        with mock.patch.object(lib, "DC_CHAT_ID_LAST_SPECIAL", 0):
            self.assertIsInstance(self.account.get_device_chat(), Chat)
        lib.dc_get_msg.return_value = ffi.CData()
        self.assertIsInstance(self.account.get_message_by_id(4), Message)

    def test_create_chat_from_address(self):
        lib.dc_create_contact.return_value = 5
        lib.dc_create_chat_by_contact_id.return_value = 6
        with mock.patch.object(lib, "DC_CHAT_ID_LAST_SPECIAL", 0):
            self.assertEqual(self.account.create_chat("a@b").id, 6)


class Messages(unittest.TestCase):
    def setUp(self):
        self.account = make_account()
        lib.dc_msg_get_id.return_value = 4

    def test_mark_seen(self):
        message = Message(self.account, ffi.CData())
        self.account.mark_seen_messages([message, 5])
        self.assertEqual(lib.dc_markseen_msgs.call_args[0][2], 2)

    def test_forward_and_delete(self):
        message = Message(self.account, ffi.CData())
        chat = Chat(self.account, 3)
        self.account.forward_messages([message], chat)
        lib.dc_forward_msgs.assert_called_once()
        self.account.delete_messages([message])
        lib.dc_delete_msgs.assert_called_once()

    def test_resend(self):
        message = Message(self.account, ffi.CData())
        lib.dc_resend_msgs.return_value = 1
        self.account.resend_messages([message])
        lib.dc_resend_msgs.return_value = 0
        with self.assertRaises(ValueError):
            self.account.resend_messages([message])


class Imex(unittest.TestCase):
    def setUp(self):
        self.account = make_account()

    def test_imex_call(self):
        self.account.imex("/tmp/backup", const.DC_IMEX_EXPORT_BACKUP, "pw")
        lib.dc_imex.assert_called_once()
        args = lib.dc_imex.call_args[0]
        self.assertEqual(args[1], const.DC_IMEX_EXPORT_BACKUP)

    def test_export_and_import_use_a_tracker(self):
        with mock.patch.object(Account, "_export", return_value=["/tmp/backup"]) as export:
            self.assertEqual(self.account.export_all("/tmp"), "/tmp/backup")
        export.assert_called_once()
        with mock.patch.object(Account, "_export", return_value=["a", "b"]):
            with self.assertRaises(RuntimeError):
                self.account.export_all("/tmp")
        with mock.patch.object(Account, "_import") as import_:
            lib.dc_is_configured.return_value = 0
            self.account.import_all("/tmp", "pw")
        import_.assert_called_once()
        with mock.patch.object(Account, "_import") as import_:
            self.account.import_self_keys("/tmp")
        import_.assert_called_once()
        with mock.patch.object(Account, "_export") as export:
            self.account.export_self_keys("/tmp")
        export.assert_called_once()

    def test_import_refuses_a_configured_account(self):
        lib.dc_is_configured.return_value = 1
        with self.assertRaises(AssertionError):
            self.account.import_all("/tmp")


class AccountEdges(unittest.TestCase):
    def setUp(self):
        self.account = make_account()

    def test_a_context_that_cannot_be_created_is_an_error(self):
        lib.reset_mock()
        lib.dc_context_new.return_value = ffi.NULL
        with mock.patch("deltachat.events.EventThread"):
            with self.assertRaises(ValueError) as raised:
                Account("db.sqlite", logging=False)
        self.assertIn("Could not dc_context_new", str(raised.exception))

    def test_preconfigure_keypair_reports_a_refusal(self):
        lib.dc_preconfigure_keypair.return_value = 1
        self.assertIsNone(self.account._preconfigure_keypair("secret"))
        lib.dc_preconfigure_keypair.return_value = 0
        with self.assertRaises(Exception):
            self.account._preconfigure_keypair("secret")

    def test_get_contact_from_a_configured_account(self):
        other = make_account()
        other.get_config = mock.Mock(return_value="value")
        lib.dc_create_contact.return_value = 5
        with mock.patch.object(lib, "dc_is_configured", return_value=1):
            self.assertIsInstance(self.account.get_contact(other), Contact)

    def test_contact_addr_and_name_from_a_configured_account(self):
        other = make_account()
        other.get_config = mock.Mock(side_effect=["a@b", "Bob"])
        with mock.patch.object(lib, "dc_is_configured", return_value=1):
            self.assertEqual(
                self.account.get_contact_addr_and_name(other), ("Bob", "a@b")
            )

    def test_a_contact_of_another_account_is_refused(self):
        other = make_account()
        with self.assertRaises(ValueError):
            self.account.get_contact_addr_and_name(Contact(other, 6))

    def test_export_and_import_wait_for_the_tracker(self):
        tracker = mock.Mock()
        tracker.wait_finish.return_value = ["/tmp/backup"]
        plugin = mock.MagicMock()
        plugin.__enter__.return_value = tracker
        with mock.patch.object(self.account, "temp_plugin", return_value=plugin), \
                mock.patch.object(self.account, "imex") as imex:
            exported = self.account._export("/tmp", const.DC_IMEX_EXPORT_BACKUP, "pw")
            self.account._import("/tmp", const.DC_IMEX_IMPORT_BACKUP, "pw")
        self.assertEqual(exported, ["/tmp/backup"])
        self.assertEqual(tracker.wait_finish.call_count, 2)
        imex.assert_any_call("/tmp", const.DC_IMEX_IMPORT_BACKUP, "pw")

    def test_a_bytes_database_path_is_passed_through(self):
        lib.reset_mock()
        lib.dc_context_new.return_value = ffi.CData()
        lib.dc_get_config.return_value = ffi.CData()
        ffi.string.return_value = b"sys.config_keys"
        with mock.patch("deltachat.events.EventThread"):
            account = Account(b"db.sqlite", logging=False)
        self.assertIsNotNone(account._dc_context)

    def test_check_is_configured_accepts_a_configured_account(self):
        with mock.patch.object(self.account, "is_configured", return_value=True):
            self.assertIsNone(self.account.check_is_configured())

    def test_contacts_without_self_do_not_ask_for_it(self):
        with mock.patch.object(self.account, "get_contacts", wraps=self.account.get_contacts):
            self.account.get_contacts("query")
        flags = lib.dc_get_contacts.call_args[0][1]
        self.assertEqual(flags, 0)

    def test_shutdown_is_quiet_when_the_event_thread_has_gone(self):
        thread = mock.Mock()
        thread.is_alive.return_value = False
        self.account._event_thread = thread
        with mock.patch.object(self.account, "stop_io"), \
                mock.patch.object(self.account, "log") as log:
            self.account.shutdown()
        self.assertFalse(any("did not terminate" in str(call) for call in log.call_args_list))

    def test_shutdown_warns_when_the_event_thread_is_still_alive(self):
        thread = mock.Mock()
        thread.is_alive.return_value = True
        self.account._event_thread = thread
        with mock.patch.object(self.account, "stop_io"):
            self.account.shutdown()
        thread.mark_shutdown.assert_called_once()
        thread.wait.assert_called_once_with(timeout=5)
        self.assertIsNone(self.account._dc_context)


class ConstModule(unittest.TestCase):
    def test_a_name_the_module_does_not_hold_is_a_key_error(self):
        with self.assertRaises(KeyError):
            const.__getattr__("no_such_name")

    def test_a_constant_is_read_from_the_library(self):
        self.assertIs(const.__getattr__("DC_CONTACT_ID_SELF"), lib.DC_CONTACT_ID_SELF)


class Qr(unittest.TestCase):
    def setUp(self):
        self.account = make_account()
        ffi.string.return_value = b"text"

    def test_setup_contact_qr(self):
        lib.dc_get_securejoin_qr.return_value = ffi.CData()
        self.assertEqual(self.account.get_setup_contact_qr(), "text")

    def test_check_qr_raises_on_error(self):
        lib.dc_lot_get_state.return_value = const.DC_QR_ERROR
        with self.assertRaises(ValueError):
            self.account.check_qr("bad")
        lib.dc_lot_get_state.return_value = const.DC_QR_ASK_VERIFYCONTACT
        self.assertIsNotNone(self.account.check_qr("ok"))

    def test_setup_contact_and_join(self):
        lib.dc_join_securejoin.return_value = 7
        with mock.patch.object(Account, "check_qr") as check:
            check.return_value.is_ask_verifycontact.return_value = True
            self.assertEqual(self.account.qr_setup_contact("qr").id, 7)
            check.return_value.is_ask_verifygroup.return_value = True
            self.assertEqual(self.account.qr_join_chat("qr").id, 7)
        lib.dc_join_securejoin.return_value = 0
        with mock.patch.object(Account, "check_qr"):
            with self.assertRaises(ValueError):
                self.account.qr_setup_contact("qr")
            with self.assertRaises(ValueError):
                self.account.qr_join_chat("qr")

    def test_set_location(self):
        lib.dc_set_location.return_value = 1
        self.assertIsNone(self.account.set_location(1.0, 2.0, 3.0))
        lib.dc_set_location.return_value = 0
        with self.assertRaises(ValueError):
            self.account.set_location()


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.account = make_account()

    def test_start_io_requires_configuration(self):
        lib.dc_is_configured.return_value = 0
        with self.assertRaises(ValueError):
            self.account.start_io()
        lib.dc_is_configured.return_value = 1
        self.account.start_io()
        lib.dc_start_io.assert_called_once()

    def test_maybe_network(self):
        self.account.maybe_network()
        lib.dc_maybe_network.assert_called_once()

    def test_configure_needs_credentials(self):
        self.account._configkeys = ["addr", "mail_pw"]
        ffi.string.return_value = b""
        with self.assertRaises(Exception):
            self.account.configure()
        ffi.string.return_value = b"value"
        import deltachat.account as account_module

        with mock.patch.object(account_module, "ConfigureTracker") as tracker:
            result = self.account.configure()
        self.assertIs(result, tracker.return_value)
        lib.dc_configure.assert_called_once()

    def test_stop_io(self):
        self.account.stop_io()
        lib.dc_stop_io.assert_called_once()
        lib.dc_stop_ongoing_process.assert_called_once()

    def test_shutdown(self):
        self.account._event_thread = mock.Mock()
        self.account._shutdown_event = mock.Mock()
        self.account.shutdown()
        self.account._event_thread.mark_shutdown.assert_called_once()
        self.assertIsNone(self.account._dc_context)
        self.account._shutdown_event.set.assert_called_once()
        self.account.shutdown()

    def test_shutdown_survives_a_thread_error(self):
        self.account._event_thread = mock.Mock()
        self.account._event_thread.wait.side_effect = RuntimeError("no")
        self.account._event_thread.is_alive.return_value = True
        self.account._shutdown_event = mock.Mock()
        self.account.shutdown()
        self.assertIsNone(self.account._dc_context)

    def test_wait_shutdown(self):
        self.account._shutdown_event = mock.Mock()
        self.assertIsNone(self.account.wait_shutdown())
        self.account._shutdown_event.wait.assert_called_once()


class ScannedQrCode(unittest.TestCase):
    def setUp(self):
        from deltachat.account import ScannedQRCode
        from deltachat.cutil import DCLot

        self.lot = mock.Mock(spec=DCLot)
        self.qr = ScannedQRCode(self.lot)

    def test_predicates(self):
        self.lot.state.return_value = const.DC_QR_ASK_VERIFYCONTACT
        self.assertTrue(self.qr.is_ask_verifycontact())
        self.lot.state.return_value = const.DC_QR_ASK_VERIFYGROUP
        self.assertTrue(self.qr.is_ask_verifygroup())
        self.lot.id.return_value = 5
        self.assertEqual(self.qr.contact_id, 5)


class CoreInfo(unittest.TestCase):
    def setUp(self):
        lib.reset_mock()

    def test_dc_info_is_parsed_into_a_dict(self):
        from deltachat.account import get_dc_info_as_dict

        lib.dc_get_info.return_value = ffi.CData()
        ffi.string.return_value = b"Version=2.70.0\n\nSqlite=3.45\nNoValue=\n"
        info = get_dc_info_as_dict("context")
        self.assertEqual(
            info, {"version": "2.70.0", "sqlite": "3.45", "novalue": ""}
        )

    def test_get_core_info_creates_and_releases_a_context(self):
        from deltachat.account import get_core_info

        lib.dc_context_new.return_value = ffi.CData()
        lib.dc_get_info.return_value = ffi.CData()
        ffi.string.return_value = b"Version=2.70.0"
        self.assertEqual(get_core_info(), {"version": "2.70.0"})
        lib.dc_context_new.assert_called_once()


class RunAccount(unittest.TestCase):
    def setUp(self):
        self.account = make_account()

    def test_run_account_configures_an_unconfigured_account(self):
        self.account._configkeys = ["addr", "mail_pw", "bot", "displayname"]
        self.account.is_configured = mock.Mock(return_value=False)
        self.account.configure = mock.Mock()
        self.account.start_io = mock.Mock()
        self.account.run_account(addr="a@b", password="pw", displayname="Alice")
        self.account.configure.return_value.wait_finish.assert_called_once()
        self.account.start_io.assert_called_once()
        self.assertEqual(
            [call[0][1] for call in lib.dc_set_config.call_args_list],
            [b"addr", b"mail_pw", b"bot", b"displayname"],
        )

    def test_run_account_on_a_configured_account(self):
        self.account.is_configured = mock.Mock(return_value=True)
        self.account.configure = mock.Mock()
        self.account.start_io = mock.Mock()
        plugin = mock.Mock()
        self.account.run_account(account_plugins=[plugin], show_ffi=False)
        self.account.configure.assert_not_called()
        self.account.add_account_plugin.assert_called_once_with(plugin)
        self.account.start_io.assert_called_once()

    def test_run_account_with_the_ffi_logger(self):
        self.account.is_configured = mock.Mock(return_value=True)
        self.account.start_io = mock.Mock()
        with mock.patch("deltachat.events.FFIEventLogger") as logger:
            self.account.run_account(show_ffi=True)
        self.account.add_account_plugin.assert_called_once_with(logger.return_value)

    def test_run_account_requires_credentials(self):
        self.account.is_configured = mock.Mock(return_value=False)
        with self.assertRaises(AssertionError):
            self.account.run_account()


if __name__ == "__main__":
    unittest.main()
