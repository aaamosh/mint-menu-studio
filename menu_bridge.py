"""Small, user-local Cinnamon menu adapter for per-category manual sorting.

Never edit /usr/share/cinnamon. Rebuild from the installed Cinnamon applet
at installation time; refuse to overwrite any unrelated user xlet or any
file modified outside this adapter. No background services are installed.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

UUID = "menu@cinnamon.org"
SYSTEM = Path("/usr/share/cinnamon/applets") / UUID
FILES = ("applet.js", "appUtils.js", "metadata.json",
         "settings-schema.json", "settings-override.json")
MARKER = ".mint-menu-studio-managed.json"


class BridgeError(RuntimeError):
    pass


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def substitute_once(value, old, new):
    if value.count(old) != 1:
        raise BridgeError("Версия Cinnamon несовместима с адаптером порядка меню.")
    return value.replace(old, new, 1)


def render(upstream):
    applet = upstream["applet.js"].decode("utf-8")
    utils = upstream["appUtils.js"].decode("utf-8")

    utils = substitute_once(utils,
'''const CMenu = imports.gi.CMenu;
''',
'''const CMenu = imports.gi.CMenu;
const Gio = imports.gi.Gio;
const GLib = imports.gi.GLib;
const ByteArray = imports.byteArray;

// The adapter fails open: missing/broken order settings retain Cinnamon's
// normal alphabetic ordering without affecting launchers.
function manualOrder() {
    try {
        const file = Gio.File.new_for_path(
            GLib.build_filenamev([GLib.get_user_config_dir(), "mint-menu-studio", "order.json"]));
        const [ok, bytes] = file.load_contents(null);
        if (!ok) return null;
        const parsed = JSON.parse(ByteArray.toString(bytes));
        if (parsed?.version !== 1 || !Array.isArray(parsed.categories) ||
            typeof parsed.apps !== "object" || parsed.apps === null) return null;
        return parsed;
    } catch (e) {
        return null;
    }
}

function sortBySavedOrder(items, ids, getId) {
    if (!Array.isArray(ids) || ids.length === 0) return items;
    const position = new Map(ids.map((id, index) => [id, index]));
    return items.sort((a, b) => {
        const pa = position.get(getId(a));
        const pb = position.get(getId(b));
        if (pa === undefined && pb === undefined) return 0;
        if (pa === undefined) return 1;
        if (pb === undefined) return -1;
        return pa - pb;
    });
}

function orderedButtonsForCategory(buttons, category) {
    const setting = manualOrder();
    const list = setting?.apps?.[category === "app" ? "@all" : category];
    if (!Array.isArray(list) || list.length === 0) return null;
    return sortBySavedOrder([...buttons], list, b => b.app.get_id());
}
''')
    utils = substitute_once(utils,
'''    dirs.sort(dirSort);
    let sortedApps = Array.from(apps.entries()).sort(appSort);''',
'''    dirs.sort(dirSort);
    const manual = manualOrder();
    if (manual) sortBySavedOrder(dirs, manual.categories, d => d.get_menu_id());
    let sortedApps = Array.from(apps.entries()).sort(appSort);''')

    applet = substitute_once(applet,
'''        this.orderDirty = false;

        this._session''',
'''        this.orderDirty = false;

        // Watching the DIRECTORY survives order.json's atomic replacement.
        this._menuStudioOrderMonitor = null;
        try {
            const folder = Gio.File.new_for_path(
                GLib.build_filenamev([GLib.get_user_config_dir(), "mint-menu-studio"]));
            this._menuStudioOrderMonitor = folder.monitor_directory(
                Gio.FileMonitorFlags.NONE, null);
            this._menuStudioOrderMonitor.connect("changed", (_monitor, file) => {
                if (file.get_basename() === "order.json")
                    this.queueRefresh(RefreshFlags.APP);
            });
        } catch (e) {
            global.logWarning("Menu Studio: menu-order watch disabled: " + e.message);
        }

        this._session''')
    applet = substitute_once(applet,
'''    on_applet_removed_from_panel () {
        Main.keybindingManager.removeXletHotKey(this, "overlay-key");
    }''',
'''    on_applet_removed_from_panel () {
        Main.keybindingManager.removeXletHotKey(this, "overlay-key");
        if (this._menuStudioOrderMonitor) {
            this._menuStudioOrderMonitor.cancel();
            this._menuStudioOrderMonitor = null;
        }
    }''')
    applet = substitute_once(applet,
'''            if (this.orderDirty) {
                this._resetSortOrder();
                this.orderDirty = false;
            }

            this.applicationsBox.get_children()''',
'''            // Each category can have its own order. Always restore the
            // alphabetical baseline before applying that category's order.
            this._resetSortOrder();
            this.orderDirty = false;

            this.applicationsBox.get_children()''')
    applet = substitute_once(applet,
'''                c.visible = b.type.includes(category) || b.type === 'app' && b.category.includes(category);
            });
        } else {
            this.orderDirty = true;''',
'''                c.visible = b.type.includes(category) || b.type === 'app' && b.category.includes(category);
            });
            if (category === "app" || (category !== "favorite" && category !== "recent")) {
                const visibleApps = this._applicationsButtons.filter(b => b.actor.visible);
                const reordered = AppUtils.orderedButtonsForCategory(visibleApps, category);
                if (reordered)
                    reordered.forEach((button, position) =>
                        this.applicationsBox.set_child_at_index(button.actor, position));
            }
        } else {
            this.orderDirty = true;''')

    # St.Entry lives inside the modal panel menu, not a regular application
    # window. Handle ordinary editing keys before the menu's navigation and
    # keybinding dispatch. The context popup is a child of the *same* menu
    # manager, so it does not introduce a second modal grab.
    applet = substitute_once(applet,
'''    _onMenuKeyPress(actor, event) {
        let symbol = event.get_key_symbol();''',
'''    _onMenuKeyPress(actor, event) {
        if (this._mmsSearchEditKey(actor, event))
            return Clutter.EVENT_STOP;
        let symbol = event.get_key_symbol();''')

    applet = substitute_once(applet,
'''        this.searchEntryText.connect('key-press-event', this._onMenuKeyPress.bind(this));
        this._previousSearchPattern = "";''',
'''        this.searchEntryText.connect('key-press-event', this._onMenuKeyPress.bind(this));
        this._mmsInstallSearchEditing();
        this._previousSearchPattern = "";''')

    applet = substitute_once(applet,
'''    _onOpenStateChanged(menu, open) {
        if (open) {''',
'''    _onOpenStateChanged(menu, open) {
        this._mmsSearchEpoch = (this._mmsSearchEpoch || 0) + 1;
        if (!open && this._mmsSearchMenu && this._mmsSearchMenu.isOpen)
            this._mmsSearchMenu.close(false);
        if (open) {
            this.searchEntryText.set_selection(-1, -1);''')

    applet = substitute_once(applet,
'''    on_applet_removed_from_panel () {
        Main.keybindingManager.removeXletHotKey(this, "overlay-key");''',
'''    on_applet_removed_from_panel () {
        this._mmsDestroySearchMenu();
        Main.keybindingManager.removeXletHotKey(this, "overlay-key");''')

    applet = substitute_once(applet,
'''    destroy() {
        this.actor._delegate = null;
        this.menu.destroy();''',
'''    destroy() {
        this._mmsDestroySearchMenu();
        this.actor._delegate = null;
        this.menu.destroy();''')

    applet = substitute_once(applet,
'''    resetSearch(){
        this.searchEntry.set_text("");
    }''',
'''    _mmsSearchSnapshot() {
        const field = this.searchEntryText;
        return {field, epoch: this._mmsSearchEpoch,
                text: field.get_text(), cursor: field.get_cursor_position(),
                bound: field.get_selection_bound()};
    }

    _mmsSearchSnapshotCurrent(snapshot) {
        return this.menu.isOpen && snapshot.field === this.searchEntryText &&
            snapshot.epoch === this._mmsSearchEpoch &&
            snapshot.field.get_text() === snapshot.text;
    }

    _mmsSearchRestore(snapshot) {
        if (!this._mmsSearchSnapshotCurrent(snapshot))
            return false;
        snapshot.field.grab_key_focus();
        snapshot.field.set_cursor_position(snapshot.cursor);
        snapshot.field.set_selection_bound(snapshot.bound);
        return true;
    }

    _mmsSearchEdit(action) {
        const field = this.searchEntryText;
        if (!this.menu.isOpen || field.has_preedit())
            return;
        const clipboard = St.Clipboard.get_default();
        const kind = St.ClipboardType.CLIPBOARD;
        if (action === "all") {
            field.set_selection(0, -1);
        } else if (action === "copy" || action === "cut") {
            const selected = field.get_selection();
            if (!selected)
                return;
            clipboard.set_text(kind, selected);
            if (action === "cut")
                field.delete_selection();
        } else if (action === "paste") {
            const snapshot = this._mmsSearchSnapshot();
            clipboard.get_text(kind, (_clipboard, value) => {
                // A slow clipboard owner must not insert into a newly
                // opened menu, or replace a selection changed meanwhile.
                if (typeof value !== "string" || !value ||
                    !this._mmsSearchSnapshotCurrent(snapshot) ||
                    field.get_cursor_position() !== snapshot.cursor ||
                    field.get_selection_bound() !== snapshot.bound ||
                    global.stage.get_key_focus() !== field)
                    return;
                const line = Array.from(value.replace(/[\\r\\n\\t]+/g, " ")
                    .replace(/\\u0000/g, "")).slice(0, 4096).join("");
                if (!line)
                    return;
                field.delete_selection();
                field.insert_text(line, field.get_cursor_position());
            });
        }
    }

    _mmsSearchEditKey(actor, event) {
        if (actor !== this.searchEntryText || !this.menu.isOpen ||
            actor.has_preedit())
            return false;
        const state = Cinnamon.get_event_state(event);
        const ctrl = !!(state & Clutter.ModifierType.CONTROL_MASK);
        const shift = !!(state & Clutter.ModifierType.SHIFT_MASK);
        const foreign = Clutter.ModifierType.MOD1_MASK |
            Clutter.ModifierType.MOD4_MASK | Clutter.ModifierType.SUPER_MASK |
            Clutter.ModifierType.META_MASK;
        if (state & foreign)
            return false;
        const key = event.get_key_symbol();
        let action = null;
        if (ctrl) {
            switch (key) {
                case Clutter.KEY_a: case Clutter.KEY_A:
                case Clutter.KEY_Cyrillic_ef: case Clutter.KEY_Cyrillic_EF: action = "all"; break;
                case Clutter.KEY_c: case Clutter.KEY_C:
                case Clutter.KEY_Cyrillic_es: case Clutter.KEY_Cyrillic_ES: action = "copy"; break;
                case Clutter.KEY_x: case Clutter.KEY_X:
                case Clutter.KEY_Cyrillic_che: case Clutter.KEY_Cyrillic_CHE: action = "cut"; break;
                case Clutter.KEY_v: case Clutter.KEY_V:
                case Clutter.KEY_Cyrillic_em: case Clutter.KEY_Cyrillic_EM: action = "paste"; break;
                case Clutter.KEY_Insert: action = "copy"; break;
            }
        } else if (shift) {
            if (key === Clutter.KEY_Insert) action = "paste";
            if (key === Clutter.KEY_Delete) action = "cut";
            if (key === Clutter.KEY_F10) {
                this._mmsOpenSearchMenu();
                return true;
            }
        }
        if (!action)
            return false;
        this._mmsSearchEdit(action);
        return true;
    }

    _mmsInstallSearchEditing() {
        const press = (_actor, event) =>
            event.get_button() === 3 && this.menu.isOpen ?
                Clutter.EVENT_STOP : Clutter.EVENT_PROPAGATE;
        const release = (_actor, event) => {
            if (event.get_button() !== 3 || !this.menu.isOpen)
                return Clutter.EVENT_PROPAGATE;
            const epoch = this._mmsSearchEpoch;
            // Do not change the active popup while Clutter still holds the
            // implicit grab for the right-button gesture.
            Mainloop.idle_add(() => {
                if (this.menu.isOpen && epoch === this._mmsSearchEpoch)
                    this._mmsOpenSearchMenu();
                return false;
            });
            return Clutter.EVENT_STOP;
        };
        for (const actor of [this.searchEntry, this.searchEntryText]) {
            actor.connect('button-press-event', press);
            actor.connect('button-release-event', release);
        }
    }

    _mmsOpenSearchMenu() {
        if (!this.menu.isOpen || this.searchEntryText.has_preedit())
            return;
        this._mmsSearchMenuSnapshot = this._mmsSearchSnapshot();
        if (!this._mmsSearchMenu) {
            const popup = new PopupMenu.PopupMenu(this.searchEntry, St.Side.TOP);
            popup.setCustomStyleClass("entry-context-menu");
            this._mmsSearchMenuItems = new Map();
            for (const [label, action] of [
                [_("Cut"), "cut"], [_("Copy"), "copy"],
                [_("Paste"), "paste"], [_("Select All"), "all"]
            ]) {
                const item = popup.addAction(label, () => {
                    const snapshot = this._mmsSearchMenuSnapshot;
                    Mainloop.idle_add(() => {
                        if (snapshot && this._mmsSearchRestore(snapshot))
                            this._mmsSearchEdit(action);
                        return false;
                    });
                });
                this._mmsSearchMenuItems.set(action, item);
            }
            Main.uiGroup.add_actor(popup.actor);
            popup.actor.hide();
            this.menu.addChildMenu(popup);
            popup.connect('open-state-changed', (_popup, open) => {
                if (!open) {
                    // Cinnamon marks the pop to absorb the triggering event.
                    // Clear it after that event, not on the next editing key.
                    Mainloop.idle_add(() => {
                        if (this.menu.isOpen && this.menuManager._activeMenu === this.menu &&
                            this._mmsSearchMenu === popup && !popup.isOpen)
                            this.menuManager._didPop = false;
                        return false;
                    });
                }
            });
            this._mmsSearchMenu = popup;
        }
        const selected = !!this.searchEntryText.get_selection();
        this._mmsSearchMenuItems.get("cut").setSensitive(selected);
        this._mmsSearchMenuItems.get("copy").setSensitive(selected);
        this._mmsSearchMenuItems.get("all").setSensitive(!!this.searchEntryText.get_text());
        this._mmsSearchMenu.open(false);
    }

    _mmsDestroySearchMenu() {
        const popup = this._mmsSearchMenu;
        this._mmsSearchMenu = null;
        this._mmsSearchMenuSnapshot = null;
        this._mmsSearchEpoch = (this._mmsSearchEpoch || 0) + 1;
        if (popup) {
            if (popup.isOpen)
                popup.close(false);
            this.menu.removeChildMenu(popup);
            popup.destroy();
        }
    }

    resetSearch(){
        this.searchEntry.set_text("");
    }''')

    return {**upstream,
            "applet.js": applet.encode("utf-8"),
            "appUtils.js": utils.encode("utf-8")}


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".mms-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def dest_root():
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "cinnamon" / "applets" / UUID


def check_owned(root):
    marker = root / MARKER
    if not root.exists():
        return None
    if root.is_symlink():
        raise BridgeError("Пользовательская папка апплета является символьной ссылкой.")
    if not marker.is_file() or marker.is_symlink():
        raise BridgeError("Уже имеется сторонняя версия апплета меню. Она не будет перезаписана.")
    try:
        info = json.loads(marker.read_bytes())
    except Exception as exc:
        raise BridgeError("Не удалось проверить существующую интеграцию.") from exc
    if info.get("version") != 1 or set(info.get("files", {})) != set(FILES):
        raise BridgeError("Неверная подпись установленной интеграции.")
    if {p.name for p in root.iterdir()} != set(FILES) | {MARKER}:
        raise BridgeError("Апплет содержит посторонние файлы, установка остановлена.")
    for name in FILES:
        path = root / name
        if not path.is_file() or path.is_symlink() or checksum(path.read_bytes()) != info["files"][name]:
            raise BridgeError("Апплет изменён вне редактора: " + name)
    return info


def install_bridge():
    if not SYSTEM.is_dir():
        raise BridgeError("Стандартный апплет Cinnamon не найден.")
    upstream = {name: (SYSTEM / name).read_bytes() for name in FILES}
    assembled = render(upstream)
    root = dest_root()
    check_owned(root)
    # Adapter reads this directory; no settings are changed by installing it.
    config = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "mint-menu-studio"
    if config.is_symlink():
        raise BridgeError("Папка порядка меню является символьной ссылкой.")
    config.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.mkdir(parents=True, exist_ok=True)
    for name, data in assembled.items():
        _atomic(root / name, data)
    info = {"version": 1, "upstream": {key: checksum(val) for key, val in upstream.items()},
            "files": {key: checksum(val) for key, val in assembled.items()}}
    _atomic(root / MARKER, (json.dumps(info, indent=2) + "\n").encode())
    return root


def uninstall_bridge():
    root = dest_root()
    if not root.exists():
        return
    # Never touch an unrelated user-local applet. A marker is needed to claim
    # ownership; once marked, hashes must still match before deleting files.
    if not (root / MARKER).is_file():
        return
    check_owned(root)
    for name in FILES:
        (root / name).unlink()
    (root / MARKER).unlink()
    root.rmdir()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--uninstall", action="store_true")
    options = parser.parse_args()
    print(uninstall_bridge() if options.uninstall else install_bridge())
