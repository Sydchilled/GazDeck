import Gio from 'gi://Gio';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const IFACE = `<node><interface name="org.gazlabs.GazDeckFocus">
  <method name="Get"><arg type="s" direction="out"/></method>
</interface></node>`;

export default class GazDeckFocus extends Extension {
    enable() {
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, '/org/gazlabs/GazDeckFocus');
    }

    disable() {
        this._dbus.unexport();
        this._dbus = null;
    }

    Get() {
        const w = global.display.focus_window;
        return JSON.stringify({
            app: w ? (w.get_wm_class() || w.get_gtk_application_id() || '') : '',
            title: w ? (w.get_title() || '') : '',
        });
    }
}
