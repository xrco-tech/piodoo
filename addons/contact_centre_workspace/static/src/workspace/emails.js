/** @odoo-module **/

import { Component, useState, useRef, useEffect, onWillStart, onWillDestroy } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";
import { useDebounced } from "@web/core/utils/timing";
import { _t } from "@web/core/l10n/translation";
import { deserializeDateTime } from "@web/core/l10n/dates";
import { when } from "./util";

const WS = "contact.centre.workspace";
const PAGE = 40;

/** The Emails section: the mail of the mailbox shown here, and one thread beside the list. */
export class ContactCentreEmails extends Component {
    static template = "contact_centre_workspace.Emails";
    static props = {
        boot: Object,
        openId: { type: [Number, Boolean], optional: true },
        setPane: Function,
        onCounts: Function,
    };

    setup() {
        this.orm = useService("orm");
        this.bus = useService("bus_service");
        this.state = useState({
            pill: "waiting",
            search: "",
            rows: [],
            total: 0,
            more: false,
            loading: true,
            sel: false,
            mail: null,
            loadingMail: false,
            infoOpen: true,
            text: "",
            sending: false,
        });
        this.when = when;
        this.threadRef = useRef("thread");
        useEffect(
            () => {
                const el = this.threadRef.el;
                if (el) {
                    el.scrollTop = el.scrollHeight;
                }
            },
            () => [this.state.mail && this.state.mail.messages.length, this.state.sel]
        );
        this.searchLater = useDebounced(() => this.loadAndLand(), 300);
        // An email came in, or a colleague answered one: show it without a reload.
        this.onBus = useDebounced(() => this.reload(), 400);
        this.bus.subscribe("contact_centre_email", this.onBus);
        onWillDestroy(() => this.bus.unsubscribe("contact_centre_email", this.onBus));
        onWillStart(async () => {
            this.pinned = this.state.sel = this.props.openId || false;
            if (this.pinned) {
                this.state.pill = "all";
            }
            await this.loadAndLand();
            if (this.props.openId) {
                await this.open(this.props.openId);
            }
        });
    }

    // ── Loading ──────────────────────────────────────────────────────────
    async loadList(limit = PAGE) {
        this.state.loading = true;
        try {
            const result = await this.orm.call(WS, "ws_emails", [], {
                pill: this.state.pill, search: this.state.search, offset: 0, limit,
            });
            this.state.rows = result.rows;
            this.state.total = result.total;
            this.state.more = result.more;
        } finally {
            this.state.loading = false;
        }
    }

    /** Nothing open, or what was open is not in the list any more: show the
     *  first row. An email just answered stays open though it left "Waiting". */
    async land() {
        const ids = this.state.rows.map((row) => row.id);
        if (ids.includes(this.state.sel) || (this.state.sel && this.state.sel === this.pinned)) {
            return;
        }
        if (ids.length) {
            await this.open(ids[0], true);
        } else {
            this.state.sel = false;
            this.state.mail = null;
        }
    }

    async loadAndLand() {
        await this.loadList();
        await this.land();
    }

    async reload() {
        await this.loadList(Math.max(PAGE, this.state.rows.length));
        if (this.state.sel && !this.state.sending) {
            const id = this.state.sel;
            const mail = await this.orm.call(WS, "ws_email", [id]).catch(() => null);
            if (mail && this.state.sel === id) {
                this.state.mail = mail;
            }
        }
        this.props.onCounts();
    }

    async loadMore() {
        const result = await this.orm.call(WS, "ws_emails", [], {
            pill: this.state.pill, search: this.state.search, offset: this.state.rows.length, limit: PAGE,
        });
        this.state.rows = this.state.rows.concat(result.rows);
        this.state.more = result.more;
    }

    async open(id, stay = false) {
        if (id !== this.state.sel) {
            this.state.text = "";
        }
        this.state.sel = id;
        this.pinned = id;
        if (!stay) {
            this.props.setPane("thread");
        }
        this.state.loadingMail = !this.state.mail;
        try {
            const mail = await this.orm.call(WS, "ws_email", [id]);
            if (this.state.sel === id) {
                this.state.mail = mail;
            }
        } finally {
            this.state.loadingMail = false;
        }
    }

    // ── List ─────────────────────────────────────────────────────────────
    get pills() {
        return [
            { key: "waiting", label: _t("Waiting"), count: this.props.boot.counts.emails || 0 },
            { key: "all", label: _t("All") },
        ];
    }

    get totalText() {
        const total = this.state.total;
        return total === 1 ? _t("1 email") : _t("%s emails", total);
    }

    setPill(key) {
        this.state.pill = key;
        this.pinned = false;
        this.loadAndLand();
    }

    onSearch(ev) {
        this.state.search = ev.target.value;
        this.pinned = false;
        this.searchLater();
    }

    // ── One email thread ─────────────────────────────────────────────────
    /** The mails, with a line for each new day. */
    get items() {
        const items = [];
        let day = "";
        for (const m of this.state.mail.messages) {
            const dt = deserializeDateTime(m.at);
            const label = dt.toFormat("d MMM yyyy");
            if (label !== day) {
                day = label;
                items.push({ key: `d${m.id}`, day: label });
            }
            items.push({ key: `m${m.id}`, m, time: dt.toFormat("HH:mm") });
        }
        return items;
    }

    full(value) {
        return value ? deserializeDateTime(value).toFormat("d MMM yyyy, HH:mm") : "";
    }

    showList() {
        this.props.setPane("list");
    }

    showMail() {
        this.props.setPane("thread");
    }

    toggleInfo() {
        this.state.infoOpen = !this.state.infoOpen;
        this.props.setPane(this.state.infoOpen ? "info" : "thread");
    }

    onText(ev) {
        this.state.text = ev.target.value;
    }

    async send() {
        const text = this.state.text.trim();
        // Not while another email is still loading: the answer would go to the one on screen.
        if (!text || this.state.sending || !this.state.mail.reply_from || this.state.mail.id !== this.state.sel) {
            return;
        }
        this.state.sending = true;
        try {
            this.state.mail = await this.orm.call(WS, "ws_email_send", [this.state.mail.id, text]);
            this.state.text = "";
        } finally {
            this.state.sending = false;
        }
        await this.loadList(Math.max(PAGE, this.state.rows.length));
        this.props.onCounts();
    }

    async done() {
        this.state.mail = await this.orm.call(WS, "ws_email_done", [this.state.mail.id]);
        await this.loadList(Math.max(PAGE, this.state.rows.length));
        this.props.onCounts();
    }
}
