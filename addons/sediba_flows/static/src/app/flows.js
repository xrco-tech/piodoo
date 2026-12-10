/** @odoo-module **/

import { Component, markup, onMounted, onPatched, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { Dialog } from "@web/core/dialog/dialog";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { browser } from "@web/core/browser/browser";
import { deserializeDateTime } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { escape as escapeHTML } from "@web/core/utils/strings";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

const MODEL = "sediba.flows";
const HOME_SIZE_KEY = "sediba_flows.home_size";
const PANEL_KEY = "sediba_flows.panel";

// Card and gap sizes of the canvas, in px. The layout is worked out from
// these alone, so no card has to be measured.
const CARD_W = 220;
const CARD_H = 110;
const GAP_X = 40;
const GAP_Y = 64;
const PAD = 32;

const KINDS = [
    ["message", _t("Message"), "fa-comment-o"],
    ["menu", _t("Menu"), "fa-list-ul"],
    ["input", _t("Question"), "fa-question-circle-o"],
    ["form", _t("Form"), "fa-list-alt"],
    ["condition", _t("Condition"), "fa-code-fork"],
    ["action", _t("Action"), "fa-bolt"],
    ["llm", _t("AI reply"), "fa-magic"],
    ["handoff", _t("Hand-over"), "fa-user-o"],
    ["jump", _t("Go to flow"), "fa-share"],
    ["wait", _t("Wait"), "fa-clock-o"],
    ["end", _t("End"), "fa-check-circle-o"],
    ["channel_switch", _t("Switch channel"), "fa-exchange"],
    ["set_variable", _t("Set variable"), "fa-pencil-square-o"],
];
const KIND = Object.fromEntries(KINDS.map(([key, label, icon]) => [key, { label, icon }]));

// The colours of our own app icons, in the order a flow's avatar takes them.
const AVATAR_TONES = ["navy", "blue", "sky", "coral", "amber"];

const STATUS = {
    draft: _t("Draft"),
    shadow: _t("Test only"),
    live: _t("Live"),
    paused: _t("Paused"),
};

const INPUT_TYPES = [
    ["text", _t("Any text")],
    ["number", _t("A number")],
    ["date", _t("A date")],
    ["email", _t("An email address")],
    ["phone", _t("A phone number")],
    ["media", _t("A photo or file")],
];

// Frames the Device tab can show the web chat widget in.
const DEVICES = [
    ["iphone", _t("iPhone")],
    ["pixel", _t("Pixel")],
    ["ipad", _t("iPad")],
    ["desktop", _t("Desktop")],
];

// An uploaded picture may be this large at most: what WhatsApp takes.
const IMAGE_MAX_BYTES = 5 * 1024 * 1024;

const ZOOM_MIN = 0.3;
const ZOOM_MAX = 2;

const BRANCHING = ["menu", "condition"];
// Kinds with a text the contact reads or hears.
const SPEAKS = ["message", "menu", "input", "form"];
// Kinds followed by one "then" step.
const HAS_THEN = ["message", "input", "form", "action", "llm", "wait", "jump", "channel_switch", "set_variable"];

/** Where each step leads, with the answer that leads there, if any. */
function leadsTo(step) {
    if (BRANCHING.includes(step.kind)) {
        return step.options
            .filter((o) => o.next_id)
            .map((o) => ({
                id: o.next_id,
                label:
                    step.kind !== "condition"
                        ? o.label
                        : o.is_default
                          ? _t("otherwise")
                          : step.condition_mode === "equals"
                            ? o.label
                            : _t("if so"),
            }));
    }
    // A jump inside this flow goes to its target; a jump into another flow
    // either never comes back, or comes back to the step after it.
    let next = step.next_id;
    if (step.kind === "jump") {
        next = step.jump_bot_id ? (step.jump_return ? step.next_id : false) : step.jump_step_id || step.next_id;
    }
    const leads = next ? [{ id: next, label: step.kind === "jump" && step.jump_bot_id ? _t("when it ends") : "" }] : [];
    // A form also leads somewhere on the channels that have no forms.
    if (step.kind === "form" && step.unsupported_id && step.unsupported_id !== next) {
        leads.push({ id: step.unsupported_id, label: _t("no forms here") });
    }
    return leads;
}

/**
 * Place the steps as a tree that starts at the first step. A step that is
 * reached a second time is not drawn twice: the card that leads back to it
 * says so in words. Steps nothing leads to sit beside the tree. A card that
 * was dragged keeps its place; `drag` is the card being dragged right now.
 */
export function layoutFlow(steps, entryId, drag, heights = {}) {
    const byId = Object.fromEntries(steps.map((s) => [s.id, s]));
    const seen = new Set();
    const make = (id, level, label) => {
        seen.add(id);
        const node = { step: byId[id], level, label, kids: [], back: [] };
        for (const target of leadsTo(byId[id])) {
            if (!byId[target.id]) {
                continue;
            }
            if (seen.has(target.id)) {
                node.back.push(byId[target.id].name);
            } else {
                node.kids.push(make(target.id, level + 1, target.label));
            }
        }
        return node;
    };
    const roots = [];
    if (entryId && byId[entryId]) {
        roots.push(make(entryId, 0, ""));
    }
    const targeted = new Set(steps.flatMap((s) => leadsTo(s).map((t) => t.id)));
    for (const pass of [(s) => !targeted.has(s.id), () => true]) {
        for (const step of steps) {
            if (!seen.has(step.id) && pass(step)) {
                roots.push(make(step.id, 0, ""));
            }
        }
    }
    let column = 0;
    const place = (node) => {
        if (!node.kids.length) {
            node.col = column++;
        } else {
            node.kids.forEach(place);
            node.col = (node.kids[0].col + node.kids[node.kids.length - 1].col) / 2;
        }
    };
    roots.forEach(place);

    // A card is as tall as what it shows, so each row of the tree is as tall
    // as its tallest card.
    const rows = [];
    const size = (node) => {
        node.h = heights[node.step.id] || CARD_H;
        rows[node.level] = Math.max(rows[node.level] || 0, node.h);
        node.kids.forEach(size);
    };
    roots.forEach(size);
    const rowY = [];
    rows.forEach((h, level) => {
        rowY[level] = level ? rowY[level - 1] + rows[level - 1] + GAP_Y : PAD;
    });

    const nodes = [];
    const walk = (node, parent) => {
        node.parent = parent;
        node.x = PAD + node.col * (CARD_W + GAP_X);
        node.y = rowY[node.level];
        // A card that was dragged stays where it was put.
        if (node.step.placed) {
            node.x = node.step.x;
            node.y = node.step.y;
        }
        if (drag && drag.id === node.step.id) {
            node.x = drag.x;
            node.y = drag.y;
        }
        nodes.push(node);
        node.kids.forEach((kid) => walk(kid, node));
    };
    roots.forEach((root) => walk(root, null));

    const edges = [];
    for (const node of nodes) {
        const parent = node.parent;
        if (!parent) {
            continue;
        }
        const x1 = parent.x + CARD_W / 2;
        const y1 = parent.y + parent.h;
        const x2 = node.x + CARD_W / 2;
        const y2 = node.y;
        const mid = (y1 + y2) / 2;
        edges.push({
            key: `${parent.step.id}-${node.step.id}`,
            path: `M ${x1} ${y1} C ${x1} ${mid}, ${x2} ${mid}, ${x2} ${y2 - 3}`,
            label: node.label,
            labelStyle: `left:${x2 - CARD_W / 2}px;top:${y2 - 26}px;width:${CARD_W}px;`,
        });
    }
    return {
        nodes,
        edges,
        width: Math.max(...nodes.map((n) => n.x), 0) + CARD_W + PAD,
        height: Math.max(...nodes.map((n) => n.y + n.h), 0) + PAD,
    };
}

function toId(value) {
    const n = Number(value);
    return value && !Number.isNaN(n) ? n : false;
}

/** What was and was not carried over, for a flow brought over from an older bot. */
class FlowNotes extends Component {
    static template = "sediba_flows.Notes";
    static components = { Dialog };
    static props = { title: String, notes: Array, close: Function };
}

/** Asks for the copy's name and says what a copy does and does not get. */
class FlowDuplicate extends Component {
    static template = "sediba_flows.Duplicate";
    static components = { Dialog };
    static props = { name: String, steps: Number, confirm: Function, close: Function };

    setup() {
        this.state = useState({ name: _t("%s (copy)", this.props.name), busy: false });
    }

    get stepsLine() {
        return this.props.steps === 1
            ? _t("Its 1 step")
            : _t("All %s steps and how they join", this.props.steps);
    }

    async confirm() {
        if (!this.state.name.trim() || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            await this.props.confirm(this.state.name.trim());
            this.props.close();
        } finally {
            this.state.busy = false;
        }
    }
}

/** Asks for the name of a new thing to connect (an email address). */
class NewAddress extends Component {
    static template = "sediba_flows.NewAddress";
    static components = { Dialog };
    static props = { title: String, hint: String, confirm: Function, close: Function };

    setup() {
        this.state = useState({ name: "", busy: false });
    }

    async confirm() {
        if (!this.state.name.trim() || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            await this.props.confirm(this.state.name.trim());
            this.props.close();
        } finally {
            this.state.busy = false;
        }
    }
}

export class SedibaFlows extends Component {
    static template = "sediba_flows.App";
    static components = { Dropdown, DropdownItem };
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.KINDS = KINDS;
        this.SPEAKS = SPEAKS;
        this.INPUT_TYPES = INPUT_TYPES;
        this.edits = 0;
        this.simInput = useRef("simInput");
        this.canvas = useRef("canvas");
        this.root = useRef("root");
        // Not passive: the handler stops the browser's own zoom.
        const onWheel = (ev) => this.canvasWheel(ev);
        onMounted(() => this.root.el.addEventListener("wheel", onWheel, { passive: false }));
        onWillUnmount(() => this.root.el && this.root.el.removeEventListener("wheel", onWheel));
        onMounted(() => this.measure());
        onPatched(() => this.measure());
        this.state = useState({
            view: "home",
            home: null,
            homeChannel: "all",
            homeStatus: "all",
            homeSearch: "",
            homeSize: this.storedHomeSize(),
            data: null,
            selectedId: false,
            draft: null,
            flowName: "",
            flowDescription: "",
            showAs: "all",
            panel: "step",
            // The side panel can be put away to give the canvas the whole width.
            panelOpen: this.storedPanelOpen(),
            zoom: 1,
            wording: false,
            // The sound of a step, once asked for: {step, src}.
            heard: null,
            listening: false,
            // How tall each card came out, by step id: read off the page.
            heights: {},
            // The card being dragged: {id, x, y}.
            drag: null,
            device: "iphone",
            deviceKey: 0,
            busy: false,
            sim: this.freshSim(),
        });
        onWillStart(async () => {
            await this.loadHome();
            // The open flow is kept in the address (as the action's record),
            // so a refresh, or a link someone was sent, comes back to it and
            // not to the list.
            if (this.props.resId) {
                try {
                    await this.openFlow(this.props.resId);
                } catch {
                    // The flow is gone or may not be read: stay on the list.
                    this.rememberFlow(false);
                }
            }
        });
        onWillUnmount(() => this.simReset());
    }

    // ── Home ─────────────────────────────────────────────────────────────

    async loadHome() {
        this.state.home = await this.orm.call(MODEL, "home", []);
    }

    statusLabel(status) {
        return STATUS[status] || status;
    }

    /** Whether the builder's side panel was left open, kept in this browser only. */
    storedPanelOpen() {
        try {
            return browser.localStorage.getItem(PANEL_KEY) !== "hidden";
        } catch {
            return true;
        }
    }

    get panelToggleLabel() {
        return this.state.panelOpen ? _t("Hide the side panel") : _t("Show the side panel");
    }

    togglePanel() {
        this.state.panelOpen = !this.state.panelOpen;
        try {
            browser.localStorage.setItem(PANEL_KEY, this.state.panelOpen ? "shown" : "hidden");
        } catch {
            // Private window or blocked storage: the choice lasts for this visit.
        }
    }

    /** The card size chosen last time, kept in this browser only. */
    storedHomeSize() {
        try {
            return browser.localStorage.getItem(HOME_SIZE_KEY) === "compact" ? "compact" : "detailed";
        } catch {
            return "detailed";
        }
    }

    get detailed() {
        return this.state.homeSize === "detailed";
    }

    pickHomeSize(size) {
        this.state.homeSize = size;
        try {
            browser.localStorage.setItem(HOME_SIZE_KEY, size);
        } catch {
            // Private window or blocked storage: the choice lasts for this visit.
        }
    }

    pickHomeChannel(code) {
        this.state.homeChannel = code;
    }

    pickHomeStatus(status) {
        this.state.homeStatus = status;
    }

    get homeFiltered() {
        return (
            this.state.homeChannel !== "all" ||
            this.state.homeStatus !== "all" ||
            Boolean(this.state.homeSearch.trim())
        );
    }

    clearHomeFilters() {
        this.state.homeChannel = "all";
        this.state.homeStatus = "all";
        this.state.homeSearch = "";
    }

    /** What the Channel drop-down says is chosen. */
    get homeChannelLabel() {
        const channel = this.state.home.channels.find((c) => c.code === this.state.homeChannel);
        return channel ? channel.name : _t("All");
    }

    get homeStatusLabel() {
        return this.state.homeStatus === "all" ? _t("All") : this.statusLabel(this.state.homeStatus);
    }

    /** The flows the Channel and Status drop-downs leave. */
    get homeFlows() {
        const { homeChannel, homeStatus } = this.state;
        // Every word typed has to be in the flow's name or its description.
        const words = this.state.homeSearch.toLowerCase().split(/\s+/).filter(Boolean);
        return this.state.home.flows.filter((f) => {
            const text = `${f.name} ${f.description}`.toLowerCase();
            return (
                (homeChannel === "all" || f.channel_codes.includes(homeChannel)) &&
                (homeStatus === "all" || f.status === homeStatus) &&
                words.every((w) => text.includes(w))
            );
        });
    }

    /** The statuses some flow has, in the order they are met in a flow's life. */
    get homeStatuses() {
        const used = new Set(this.state.home.flows.map((f) => f.status));
        return ["live", "shadow", "draft", "paused"].filter((s) => used.has(s));
    }

    channelCount(code) {
        return this.state.home.flows.filter((f) => f.channel_codes.includes(code)).length;
    }

    statusCount(status) {
        return this.state.home.flows.filter((f) => f.status === status).length;
    }

    /** The lettered square on a flow's card: its first letter or digit. */
    avatarLetter(flow) {
        const match = (flow.name || "").match(/[\p{L}\p{N}]/u);
        return match ? match[0].toUpperCase() : "?";
    }

    /** One of the five icon colours, fixed by the flow itself so it never changes. */
    avatarTone(flow) {
        return AVATAR_TONES[flow.id % AVATAR_TONES.length];
    }

    stepsLabel(flow) {
        return flow.steps === 1 ? _t("1 step") : _t("%s steps", flow.steps);
    }

    editedLabel(flow) {
        return deserializeDateTime(flow.edited).toRelative();
    }

    stripLabel(flow) {
        return _t("Conversations started per day, last %s days", flow.usage.days.length);
    }

    /** One bar of the activity strip: as tall as its day's share of the busiest day. */
    stripStyle(flow, n) {
        const most = Math.max(...flow.usage.days, 1);
        return `height: ${n ? Math.max(3, Math.round((n / most) * 28)) : 2}px`;
    }

    /** Copy a flow, from its card or from inside it, then open the copy. */
    duplicateFlow(id, name, steps) {
        this.dialog.add(FlowDuplicate, {
            name,
            steps,
            confirm: async (copyName) => {
                const copy = await this.orm.call(MODEL, "duplicate_flow", [id, copyName]);
                await this.simReset();
                await this.openFlow(copy);
                this.notification.add(_t("This is the copy: a draft with nothing connected."), {
                    type: "success",
                });
            },
        });
    }

    duplicateOpenFlow() {
        const { flow, steps } = this.state.data;
        this.duplicateFlow(flow.id, flow.name, steps.length);
    }

    /** An account as one short line: its name, then its number, code or address. */
    linkLabel(link) {
        return link.address ? `${link.name} · ${link.address}` : link.name;
    }

    /** Open the account's own form over the screen, so nothing here is lost. */
    openRecord(link) {
        return this.action.doAction({
            type: "ir.actions.act_window",
            name: link.name,
            res_model: link.model,
            res_id: link.res_id,
            views: [[false, "form"]],
            target: "new",
        });
    }

    async tryFlow(id) {
        await this.openFlow(id);
        await this.openTry();
    }

    async newFlow() {
        const id = await this.orm.call(MODEL, "create_flow", []);
        await this.openFlow(id);
    }

    /** Copy an older bot into Interaction Flows as a draft, then open the copy. */
    async importLegacy(id) {
        this.state.busy = true;
        try {
            await this.openFlow(await this.orm.call(MODEL, "import_legacy", [id]));
        } finally {
            this.state.busy = false;
        }
    }

    /** Put the open flow in the address, or take it out when back on the list. */
    rememberFlow(id) {
        if (this.props.updateActionState) {
            this.props.updateActionState({ resId: id });
        }
    }

    async openFlow(id) {
        this.setData(await this.orm.call(MODEL, "load", [id]), false);
        this.state.showAs = "all";
        this.state.panel = "step";
        this.state.zoom = 1;
        this.state.sim = this.freshSim();
        this.state.view = "builder";
        this.rememberFlow(id);
    }

    async backHome() {
        await this.simReset();
        await this.loadHome();
        this.state.view = "home";
        this.state.data = null;
        this.rememberFlow(false);
    }

    // ── Builder: data ────────────────────────────────────────────────────

    /** Take a fresh copy of the flow; `select` is the step to show in the panel. */
    setData(data, select) {
        this.state.data = data;
        this.state.flowName = data.flow.name;
        this.state.flowDescription = data.flow.description || "";
        const step = data.steps.find((s) => s.id === select);
        this.state.selectedId = step ? step.id : false;
        this.state.draft = step ? JSON.parse(JSON.stringify(step)) : null;
        this.state.wording = Boolean(step && step.overrides.some((o) => o.body || o.hide));
    }

    get canEdit() {
        return this.state.data.can_edit;
    }

    get flowChannels() {
        const ids = this.state.data.flow.channel_ids;
        return this.state.data.channels.filter((c) => ids.includes(c.id));
    }

    get layout() {
        return layoutFlow(
            this.state.data.steps,
            this.state.data.flow.entry_id,
            this.state.drag,
            this.state.heights
        );
    }

    get canvasStyle() {
        const { width, height } = this.layout;
        return `width:${width}px;height:${height}px;transform:scale(${this.state.zoom});`;
    }

    get zoomLabel() {
        return `${Math.round(this.state.zoom * 100)}%`;
    }

    setZoom(delta) {
        this.zoomTo(Math.round((this.state.zoom + delta) * 10) / 10);
    }

    zoomTo(zoom) {
        this.state.zoom = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, zoom));
    }

    /**
     * Zoom with the pointer over the canvas: Ctrl or Cmd with the wheel, or
     * a pinch on a trackpad (which the browser reports the same way). The
     * browser's own page zoom is held back while the pointer is there. A
     * plain wheel still scrolls the canvas.
     */
    canvasWheel(ev) {
        if (!(ev.ctrlKey || ev.metaKey) || !ev.target.closest(".o_sfl_canvas_wrap")) {
            return;
        }
        ev.preventDefault();
        // A pinch sends many small steps, a wheel a few large ones.
        const step = Math.max(-0.2, Math.min(0.2, -ev.deltaY * 0.01));
        this.zoomTo(Math.round((this.state.zoom + step) * 100) / 100);
    }

    kindLabel(kind) {
        return KIND[kind] ? KIND[kind].label : kind;
    }

    kindIcon(kind) {
        return `fa ${KIND[kind] ? KIND[kind].icon : "fa-circle-o"}`;
    }

    cardStyle(node) {
        return `left:${node.x}px;top:${node.y}px;width:${CARD_W}px;min-height:${CARD_H}px;`;
    }

    cardClass(node) {
        const step = node.step;
        let cls = `o_sfl_card o_sfl_kind_${step.kind}`;
        if (step.id === this.state.selectedId) {
            cls += " o_sfl_selected";
        }
        if (this.outState(step) === "skip") {
            cls += " o_sfl_skipped";
        }
        return cls;
    }

    /** One line under the step's name: what it says, as the chosen channel shows it. */
    cardText(step) {
        const code = this.state.showAs;
        if (code !== "all") {
            const out = step.out[code];
            return out ? out.body || out.how : "";
        }
        if (SPEAKS.includes(step.kind)) {
            return step.body;
        }
        if (step.kind === "handoff") {
            return step.handoff_message;
        }
        if (step.kind === "condition") {
            return step.condition;
        }
        if (step.kind === "llm") {
            const agent = this.aiAgent(step);
            return agent ? _t("Answered by %s", agent.name) : step.llm_prompt;
        }
        if (step.kind === "set_variable") {
            return step.variable_name ? `${step.variable_name} = ${step.variable_value}` : "";
        }
        if (step.kind === "jump" && step.jump_bot_id) {
            const flow = this.state.data.flows.find((f) => f.id === step.jump_bot_id);
            return flow ? flow.name : "";
        }
        return "";
    }

    /** "warn" when a channel cannot show the step as written, "skip" when it is left out. */
    outState(step) {
        const code = this.state.showAs;
        const outs = code === "all" ? Object.values(step.out) : [step.out[code]].filter(Boolean);
        if (code !== "all" && outs.length && outs[0].state === "skip") {
            return "skip";
        }
        return outs.some((o) => o.state === "warn") ? "warn" : "ok";
    }

    // ── Cards as the chosen channel shows them ───────────────────────────

    /**
     * Read how tall each card came out, and lay the canvas out again if any
     * changed. A card's height does not depend on where it sits, so this
     * settles after one more pass.
     */
    measure() {
        const el = this.canvas.el;
        if (!el) {
            return;
        }
        const heights = {};
        for (const card of el.querySelectorAll("[data-step]")) {
            heights[card.dataset.step] = card.offsetHeight;
        }
        const now = this.state.heights;
        const keys = Object.keys(heights);
        if (keys.length !== Object.keys(now).length || keys.some((k) => now[k] !== heights[k])) {
            this.state.heights = heights;
        }
    }

    /**
     * What the chosen channel sends for this step, when there is something
     * to show as that channel would: its text, and its buttons if it has
     * any. Nothing under "All", for a step that sends nothing, or for one
     * the channel skips.
     */
    cardOut(step) {
        const code = this.state.showAs;
        const out = code === "all" ? null : step.out[code];
        if (
            !out ||
            out.state === "skip" ||
            (!out.body && !out.options.length && !out.header && !out.footer && !out.image)
        ) {
            return null;
        }
        return out;
    }

    /**
     * A text as a channel shows it. WhatsApp turns *bold*, _italic_,
     * ~strike~ and ```code``` into formatting; every other channel shows
     * the characters as typed.
     */
    channelText(text, code) {
        const escaped = escapeHTML(text || "");
        if (code !== "whatsapp") {
            return markup(escaped);
        }
        return markup(
            escaped
                .replace(/```([^`]+)```/g, "<code>$1</code>")
                .replace(/\*([^*\n]+)\*/g, "<strong>$1</strong>")
                .replace(/(^|[\s(])_([^_\n]+)_(?=$|[\s).,!?])/g, "$1<em>$2</em>")
                .replace(/~([^~\n]+)~/g, "<s>$1</s>")
        );
    }

    // ── Usage ────────────────────────────────────────────────────────────

    /** Only steps that say something are counted; the others send nothing to count. */
    hasUsage(step) {
        return ["message", "menu", "input", "form", "handoff", "llm", "channel_switch"].includes(step.kind);
    }

    /** Contacts this step was reached by, as a share of the most-reached step. */
    reachPct(step) {
        const most = this.state.data.flow.reached_most;
        return most ? Math.round((step.reached / most) * 100) : 0;
    }

    /** How many fewer contacts reached this step than the step that leads to it, in %. */
    dropOff(node) {
        const before = node.parent && node.parent.step.reached;
        if (!before || !this.hasUsage(node.parent.step)) {
            return null;
        }
        const pct = Math.round((1 - node.step.reached / before) * 100);
        return pct > 0 ? pct : null;
    }

    usageTitle(node) {
        const drop = this.dropOff(node);
        let title = `${node.step.reached} ${_t("contacts reached this step")}, ${this.reachPct(node.step)}% ${_t("of the most-reached step")}.`;
        if (drop !== null) {
            title += ` ${drop}% ${_t("fewer than the step before")}.`;
        }
        return title;
    }

    // ── Dragging a card ──────────────────────────────────────────────────

    cardDown(ev, node) {
        if (!this.canEdit || ev.button !== 0) {
            return;
        }
        this.dragging = { id: node.step.id, sx: ev.clientX, sy: ev.clientY, ox: node.x, oy: node.y, moved: false };
        ev.currentTarget.setPointerCapture(ev.pointerId);
    }

    cardMove(ev) {
        const d = this.dragging;
        if (!d) {
            return;
        }
        const dx = (ev.clientX - d.sx) / this.state.zoom;
        const dy = (ev.clientY - d.sy) / this.state.zoom;
        // A few pixels of wobble is still a click, not a drag.
        if (!d.moved && Math.hypot(dx, dy) < 5) {
            return;
        }
        d.moved = true;
        this.state.drag = {
            id: d.id,
            x: Math.max(0, Math.round(d.ox + dx)),
            y: Math.max(0, Math.round(d.oy + dy)),
        };
    }

    async cardUp() {
        const d = this.dragging;
        this.dragging = null;
        const place = this.state.drag;
        if (!d || !d.moved || !place) {
            this.state.drag = null;
            return;
        }
        // The click that follows letting go must not select the card.
        this.justDragged = true;
        const step = this.state.data.steps.find((s) => s.id === d.id);
        Object.assign(step, { placed: true, x: place.x, y: place.y });
        this.state.drag = null;
        await this.orm.call(MODEL, "move_step", [d.id, place.x, place.y]);
    }

    cardClick(id) {
        if (this.justDragged) {
            this.justDragged = false;
            return;
        }
        // A step is changed in the side panel, so clicking one brings the panel
        // back, on its Step tab. Dragging a card does not.
        if (!this.state.panelOpen) {
            this.state.panelOpen = true;
            this.state.panel = "step";
        }
        this.select(id);
    }

    /** Notes left by bringing the flow over; none for a flow made here. */
    get flowNotes() {
        return this.state.data.flow.notes || [];
    }

    openNotes() {
        const from = this.state.data.flow.legacy_name;
        this.dialog.add(FlowNotes, {
            title: from ? _t("Brought over from “%s”", from) : _t("Notes"),
            notes: this.flowNotes,
        });
    }

    get anyPlaced() {
        return this.state.data.steps.some((s) => s.placed);
    }

    async tidy() {
        this.edits++;
        this.setData(await this.orm.call(MODEL, "tidy", [this.state.data.flow.id]), this.state.selectedId);
    }

    // ── Device ───────────────────────────────────────────────────────────

    get devices() {
        return DEVICES;
    }

    openDevice() {
        this.state.panel = "device";
        this.state.deviceKey++;
    }

    pickDevice(key) {
        this.state.device = key;
    }

    /** The preview's address; the counter makes "Start again" load it afresh. */
    get deviceUrl() {
        return `${this.state.data.flow.device_url}&_ts=${this.state.deviceKey}`;
    }

    select(id) {
        const step = this.state.data.steps.find((s) => s.id === id);
        this.state.selectedId = step ? step.id : false;
        this.state.draft = step ? JSON.parse(JSON.stringify(step)) : null;
        this.state.wording = Boolean(step && step.overrides.some((o) => o.body || o.hide));
        this.state.panel = "step";
        if (!step || !this.state.heard || this.state.heard.step !== step.id) {
            this.state.heard = null;
        }
    }

    /** Which field the panel's "Then" writes: a jump inside this flow keeps its target apart. */
    get thenField() {
        const d = this.state.draft;
        return d.kind === "jump" && !d.jump_bot_id ? "jump_step_id" : "next_id";
    }

    otherSteps(id) {
        return this.state.data.steps.filter((s) => s.id !== id);
    }

    // ── Builder: saving ──────────────────────────────────────────────────

    /** Any typing in the panel; a save that comes back older than this is not shown over it. */
    touch() {
        this.edits++;
    }

    async apply(method, args, select) {
        const mark = this.edits;
        const data = await this.orm.call(MODEL, method, args);
        if (mark !== this.edits) {
            // Typed again meanwhile: keep what is on screen, refresh the canvas only.
            this.state.data = data;
            return data;
        }
        this.setData(data, select === undefined ? this.state.selectedId : select);
        return data;
    }

    async saveStep() {
        const d = this.state.draft;
        if (!d || !this.canEdit) {
            return;
        }
        await this.apply("save_step", [
            d.id,
            {
                name: d.name,
                kind: d.kind,
                body: d.body,
                header: d.header,
                footer: d.footer,
                image_url: d.image_url,
                image_alt: d.image_alt,
                next_id: d.next_id,
                options: d.options,
                input_type: d.input_type,
                save_to: d.save_to,
                condition: d.condition,
                condition_mode: d.condition_mode,
                handoff_message: d.handoff_message,
                jump_bot_id: d.jump_bot_id,
                jump_step_id: d.jump_step_id,
                wait_seconds: Number(d.wait_seconds) || 0,
                end_outcome: d.end_outcome,
                llm_prompt: d.llm_prompt,
                llm_use_sediba: d.llm_use_sediba,
                llm_agent_id: d.llm_agent_id,
                jump_return: d.jump_return,
                variable_name: d.variable_name,
                variable_value: d.variable_value,
                form_key: d.form_key,
                form_button: d.form_button,
                form_prefill: d.form_prefill,
                unsupported_id: d.unsupported_id,
                overrides: d.overrides,
            },
        ]);
    }

    /** The agent of the AI Agents app that answers this step, if it picked one. */
    aiAgent(step) {
        return step.llm_agent_id && (this.state.data.ai_agents || []).find((a) => a.id === step.llm_agent_id);
    }

    setField(name, value, isId) {
        this.touch();
        this.state.draft[name] = isId ? toId(value) : value;
        return this.saveStep();
    }

    setOption(option, name, value, isId) {
        this.touch();
        option[name] = isId ? toId(value) : value;
        return this.saveStep();
    }

    // ── Form step ────────────────────────────────────────────────────────

    /** The form the step in the panel opens, or nothing. */
    get draftForm() {
        const d = this.state.draft;
        return (this.state.data.forms || []).find((f) => f.key === d.form_key);
    }

    /** How a later step writes one answer of the form. */
    answerPlaceholder(field) {
        return `{{state.${this.state.draft.save_to || "form"}.${field}}}`;
    }

    addPrefill() {
        this.touch();
        this.state.draft.form_prefill.push({ name: "", value: "" });
    }

    removePrefill(index) {
        this.touch();
        this.state.draft.form_prefill.splice(index, 1);
        return this.saveStep();
    }

    /** Upload a picture from this computer as the step's image. */
    async imagePicked(ev) {
        const file = ev.target.files[0];
        ev.target.value = "";
        if (!file) {
            return;
        }
        if (file.size > IMAGE_MAX_BYTES) {
            this.notification.add(_t("That picture is over 5 MB. Choose a smaller one."), { type: "warning" });
            return;
        }
        const data = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
            reader.onerror = () => reject(reader.error);
            reader.readAsDataURL(file);
        });
        this.edits++;
        this.setData(
            await this.orm.call(MODEL, "set_image", [this.state.draft.id, file.name, data]),
            this.state.selectedId
        );
    }

    /** Play what a caller hears on this step: the recording, or the computer voice. */
    async listen(channelId) {
        const stepId = this.state.draft.id;
        this.state.heard = null;
        this.state.listening = true;
        try {
            const src = await this.orm.call(MODEL, "voice_listen", [stepId, channelId]);
            if (this.state.selectedId === stepId) {
                this.state.heard = { step: stepId, src };
            }
        } finally {
            this.state.listening = false;
        }
    }

    async recordingPicked(channelId, ev) {
        const file = ev.target.files[0];
        ev.target.value = "";
        if (!file) {
            return;
        }
        if (file.size > IMAGE_MAX_BYTES) {
            this.notification.add(_t("That recording is over 5 MB. Choose a shorter one."), { type: "warning" });
            return;
        }
        const data = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
            reader.onerror = () => reject(reader.error);
            reader.readAsDataURL(file);
        });
        this.edits++;
        this.state.heard = null;
        this.setData(
            await this.orm.call(MODEL, "set_recording", [this.state.draft.id, channelId, file.name, data]),
            this.state.selectedId
        );
    }

    async removeRecording(channelId) {
        this.edits++;
        this.state.heard = null;
        this.setData(
            await this.orm.call(MODEL, "remove_recording", [this.state.draft.id, channelId]),
            this.state.selectedId
        );
    }

    /** The language a spoken channel reads the flow in, when it has a choice. */
    connectionVoice(channelId) {
        const found = this.state.data.flow.connections.find((c) => c.channel_id === channelId);
        return found ? found.voice : false;
    }

    async removeImage() {
        this.edits++;
        this.setData(await this.orm.call(MODEL, "remove_image", [this.state.draft.id]), this.state.selectedId);
    }

    /** What the flow could be connected to on one channel (USSD: the codes). */
    connectionOptions(channelId) {
        const found = this.state.data.flow.connections.find((c) => c.channel_id === channelId);
        return found ? found.options : [];
    }

    /** Connect the flow to a code, or take it off, after saying what changes. */
    connectOption(channelId, option, on) {
        const flow = this.state.data.flow;
        const apply = async () => {
            this.edits++;
            this.setData(
                await this.orm.call(MODEL, "connect_channel", [flow.id, channelId, option.id, on]),
                this.state.selectedId
            );
        };
        const noun = this.connectionNoun(channelId);
        this.dialog.add(ConfirmationDialog, {
            title: on ? _t("Connect this %s?", noun) : _t("Disconnect this %s?", noun),
            // Each channel says in its own words what connecting changes.
            body: (on ? option.ask_on : option.ask_off) || option.label,
            confirmLabel: on ? _t("Connect") : _t("Disconnect"),
            confirm: apply,
            cancel: () => {},
        });
    }

    /** What a thing to connect is called on a channel: a code, a number, a sender. */
    connectionNoun(channelId) {
        const found = this.state.data.flow.connections.find((c) => c.channel_id === channelId);
        return (found && found.noun) || "code";
    }

    /** The words that start the flow on a channel, or false where none can. */
    connectionKeywords(channelId) {
        const found = this.state.data.flow.connections.find((c) => c.channel_id === channelId);
        return found ? found.keywords : false;
    }

    async keywordCall(method, args) {
        this.edits++;
        this.setData(
            await this.orm.call(MODEL, method, [this.state.data.flow.id, ...args]),
            this.state.selectedId
        );
    }

    async addKeyword(channelId, ev) {
        const input = ev.target.elements.word;
        const word = input.value.trim();
        if (!word) {
            return;
        }
        await this.keywordCall("add_keyword", [channelId, word]);
        input.value = "";
    }

    removeKeyword(channelId, word) {
        return this.keywordCall("remove_keyword", [channelId, word]);
    }

    /** Taking every other message is a big step, so it asks first. */
    setAnyMessage(channelId, ev) {
        const on = ev.target.checked;
        if (!on) {
            return this.keywordCall("set_any_message", [channelId, false]);
        }
        ev.target.checked = false;
        this.dialog.add(ConfirmationDialog, {
            title: _t("Take any message?"),
            body: _t(
                "Once this flow is live or test only, every message that comes in on its number and matches no flow's keyword will start it. That includes messages an older bot or Chat2Work also answers, so a contact could get two replies."
            ),
            confirmLabel: _t("Take any message"),
            confirm: () => this.keywordCall("set_any_message", [channelId, true]),
            cancel: () => {},
        });
    }

    /** Whether a new thing to connect can be made here, and what to show with it. */
    connectionNew(channelId) {
        const found = this.state.data.flow.connections.find((c) => c.channel_id === channelId);
        return found ? found.new : false;
    }

    /** "a number", "an address". */
    withArticle(noun) {
        return (/^[aeiou]/i.test(noun) ? _t("an") : _t("a")) + " " + noun;
    }

    /** Where a missing thing is set up: its list, opened over the screen. */
    openSetup(line) {
        return this.action.doAction({
            type: "ir.actions.act_window",
            name: line.open_label,
            res_model: line.open_model,
            views: [[false, "list"], [false, "form"]],
            target: "new",
        });
    }

    newConnection(channelId) {
        const noun = this.connectionNoun(channelId);
        this.dialog.add(NewAddress, {
            title: _t("New %s", noun),
            hint: (this.connectionNew(channelId) || {}).hint || "",
            confirm: async (name) => {
                this.edits++;
                this.setData(
                    await this.orm.call(MODEL, "connect_new", [this.state.data.flow.id, channelId, name]),
                    this.state.selectedId
                );
            },
        });
    }

    pickOption(channelId, ev) {
        if (ev.target.value === "new") {
            ev.target.value = "";
            return this.newConnection(channelId);
        }
        const id = Number(ev.target.value);
        ev.target.value = "";
        const option = this.connectionOptions(channelId).find((o) => o.id === id);
        if (option) {
            this.connectOption(channelId, option, true);
        }
    }

    /** The connected choice a line stands for, so Disconnect can sit on its row. */
    lineOption(options, line) {
        return options.find((o) => o.connected && o.id === line.option_id);
    }

    /** A choice in the list: the account first, then its code and what it runs today. */
    optionLabel(option) {
        const what = option.name ? [option.name, option.code].filter(Boolean).join(" · ") : option.label;
        if (option.note) {
            return `${what} (${option.note})`;
        }
        return option.runs ? _t("%(what)s (now runs %(runs)s)", { what, runs: option.runs }) : what;
    }

    /** What the flow is connected to on one channel, as lines to read. */
    connectionLines(channelId) {
        const found = this.state.data.flow.connections.find((c) => c.channel_id === channelId);
        return found ? found.lines : [];
    }

    setHide(row, hide) {
        this.touch();
        row.hide = hide;
        return this.saveStep();
    }

    /** The values a "which value" condition names, without its "otherwise". */
    get valueBranches() {
        return this.state.draft.options.filter((o) => !o.is_default);
    }

    removeOption(option) {
        this.touch();
        const options = this.state.draft.options;
        options.splice(options.indexOf(option), 1);
        return this.saveStep();
    }

    addChoice() {
        this.touch();
        this.state.draft.options.push({ id: false, label: "", next_id: false, is_default: false });
    }

    removeChoice(index) {
        this.touch();
        this.state.draft.options.splice(index, 1);
        return this.saveStep();
    }

    /** A condition has two ways out, kept as two answers: "if so" and "otherwise". */
    branch(isDefault) {
        return this.state.draft.options.find((o) => o.is_default === isDefault);
    }

    setBranch(isDefault, value) {
        this.touch();
        let option = this.branch(isDefault);
        if (!option) {
            option = { id: false, label: isDefault ? _t("Otherwise") : _t("If so"), next_id: false, is_default: isDefault };
            this.state.draft.options.push(option);
        }
        option.next_id = toId(value);
        return this.saveStep();
    }

    async addStep(afterId, optionId) {
        this.edits++;
        const data = await this.orm.call(MODEL, "add_step", [
            this.state.data.flow.id,
            afterId || false,
            optionId || false,
        ]);
        this.setData(data, data.new_id);
        this.state.panel = "step";
    }

    addStepFromToolbar() {
        const d = this.state.draft;
        return this.addStep(d && HAS_THEN.includes(d.kind) ? d.id : false, false);
    }

    deleteStep() {
        const d = this.state.draft;
        this.dialog.add(ConfirmationDialog, {
            title: _t("Delete this step?"),
            body: _t("“%s” is removed. Whatever led to it will lead to the step after it.", d.name),
            confirmLabel: _t("Delete"),
            confirm: async () => {
                this.edits++;
                this.setData(await this.orm.call(MODEL, "delete_step", [d.id]), false);
            },
            cancel: () => {},
        });
    }

    moreSettings() {
        const id = this.state.draft.id;
        this.action.doAction(
            {
                type: "ir.actions.act_window",
                res_model: "comm.bot.step",
                res_id: id,
                views: [[false, "form"]],
                target: "new",
            },
            {
                onClose: async () => {
                    this.edits++;
                    this.setData(await this.orm.call(MODEL, "load", [this.state.data.flow.id]), id);
                },
            }
        );
    }

    // ── Builder: the flow itself ─────────────────────────────────────────

    async saveFlow(vals) {
        this.edits++;
        this.setData(
            await this.orm.call(MODEL, "save_flow", [this.state.data.flow.id, vals]),
            this.state.selectedId
        );
        if (this.state.showAs !== "all" && !this.flowChannels.some((c) => c.code === this.state.showAs)) {
            this.state.showAs = "all";
        }
    }

    saveDescription() {
        const description = this.state.flowDescription.trim();
        if (description !== (this.state.data.flow.description || "")) {
            return this.saveFlow({ description });
        }
    }

    renameFlow() {
        const name = this.state.flowName.trim();
        if (!name) {
            this.state.flowName = this.state.data.flow.name;
            return;
        }
        if (name !== this.state.data.flow.name) {
            return this.saveFlow({ name });
        }
    }

    toggleChannel(id) {
        const ids = this.state.data.flow.channel_ids;
        return this.saveFlow({
            channel_ids: ids.includes(id) ? ids.filter((c) => c !== id) : [...ids, id],
        });
    }

    get isLive() {
        return this.state.data.flow.status === "live";
    }

    toggleLive() {
        if (this.isLive) {
            return this.saveFlow({ status: "paused" });
        }
        const names = this.flowChannels.map((c) => c.name).join(", ");
        this.dialog.add(ConfirmationDialog, {
            title: _t("Go live?"),
            body: names
                ? _t("From now on this flow answers real contacts on: %s.", names)
                : _t("This flow has no channel yet. Choose at least one first."),
            confirmLabel: _t("Go live"),
            confirm: () => this.saveFlow({ status: "live" }),
            cancel: () => {},
        });
    }

    // ── Try it ───────────────────────────────────────────────────────────

    freshSim() {
        return {
            channel: "",
            session: false,
            messages: [],
            waiting: "none",
            options: [],
            // The form the walk waits for, and what was typed into it.
            form: { name: "", fields: [] },
            formValues: {},
            answers: [],
            input: "",
            busy: false,
            error: "",
            // Who the test contact is, and the variables to start with.
            name: "",
            mobile: "",
            groups: [],
            ready: false,
            editing: false,
        };
    }

    async openTry() {
        // Try it lives in the side panel, so asking for it brings the panel back.
        this.state.panelOpen = true;
        this.state.panel = "try";
        const sim = this.state.sim;
        if (!sim.channel || !this.flowChannels.some((c) => c.code === sim.channel)) {
            sim.channel = this.flowChannels.length ? this.flowChannels[0].code : "";
        }
        if (!sim.session) {
            await this.simSetup();
        }
    }

    /** Ask who the test contact is and which variables the flow has. */
    async simSetup() {
        const sim = this.state.sim;
        const setup = await this.orm.call(MODEL, "try_setup", [this.state.data.flow.id]);
        sim.name = setup.name;
        sim.mobile = setup.mobile;
        sim.groups = setup.groups;
        sim.ready = true;
    }

    get simChannelName() {
        const channel = this.flowChannels.find((c) => c.code === this.state.sim.channel);
        return channel ? channel.name : "";
    }

    /** The values typed for the variables, as {name: text}. */
    simValues() {
        const values = {};
        for (const group of this.state.sim.groups) {
            for (const variable of group.variables) {
                values[variable.name] = variable.value;
            }
        }
        return values;
    }

    simTake(res) {
        const sim = this.state.sim;
        sim.busy = false;
        if (res.error) {
            sim.error = res.error;
            return;
        }
        sim.error = "";
        sim.session = res.session_id;
        sim.messages = res.messages;
        sim.waiting = res.waiting;
        sim.options = res.current_options || [];
        sim.form = res.form || { name: "", fields: [] };
        sim.formValues = {};
        sim.answers = res.answers || [];
        // Show what each variable holds now, so the next change starts from it.
        for (const group of sim.groups) {
            for (const variable of group.variables) {
                variable.value = res.variables[variable.name] ?? "";
            }
        }
    }

    async simStart() {
        const sim = this.state.sim;
        if (!sim.channel || sim.busy) {
            return;
        }
        const values = this.simValues();
        await this.simStop();
        sim.busy = true;
        sim.editing = false;
        this.simTake(
            await this.orm.call(MODEL, "try_start", [
                this.state.data.flow.id,
                sim.channel,
                sim.name,
                sim.mobile,
                values,
            ])
        );
    }

    /** Back to the form that asks who the contact is, with fresh values. */
    async simRestart() {
        await this.simStop();
        await this.simSetup();
    }

    async simApply() {
        const sim = this.state.sim;
        if (!sim.session || sim.busy) {
            return;
        }
        sim.busy = true;
        this.simTake(
            await this.orm.call(MODEL, "try_apply", [sim.session, sim.name, sim.mobile, this.simValues()])
        );
        sim.editing = false;
    }

    async simSend(text) {
        const sim = this.state.sim;
        const body = (text === undefined ? sim.input : text).trim();
        if (!body || !sim.session || sim.busy) {
            return;
        }
        sim.input = "";
        if (this.simInput.el) {
            this.simInput.el.value = "";
        }
        sim.busy = true;
        this.simTake(await this.orm.call(MODEL, "try_reply", [sim.session, body]));
    }

    /** Send the form back with what was typed for each answer. */
    async simSendForm() {
        const sim = this.state.sim;
        if (!sim.session || sim.busy) {
            return;
        }
        const answers = {};
        for (const field of sim.form.fields) {
            answers[field] = sim.formValues[field] || "";
        }
        sim.busy = true;
        this.simTake(await this.orm.call(MODEL, "try_form", [sim.session, answers]));
    }

    simKey(ev) {
        if (ev.key === "Enter") {
            this.simSend();
        }
    }

    async simStop() {
        const sim = this.state.sim;
        if (sim.session) {
            const session = sim.session;
            sim.session = false;
            await this.orm.call(MODEL, "try_stop", [session]);
        }
        sim.messages = [];
        sim.waiting = "none";
        sim.options = [];
        sim.form = { name: "", fields: [] };
        sim.formValues = {};
        sim.answers = [];
        sim.error = "";
    }

    // Kept under its first name: leaving the builder calls it.
    simReset() {
        return this.simStop();
    }

    /**
     * A USSD handset shows one screen at a time: what the flow said since the
     * contact's last reply.
     */
    get simScreen() {
        const messages = this.state.sim.messages;
        let from = 0;
        messages.forEach((m, i) => {
            if (m.direction === "inbound") {
                from = i + 1;
            }
        });
        return messages
            .slice(from)
            .map((m) => m.body)
            .join("\n");
    }

    /** WhatsApp shows a menu's choices as buttons, so the numbered list is left out of the text. */
    get simButtons() {
        const sim = this.state.sim;
        return sim.channel === "whatsapp" && sim.waiting === "menu" ? sim.options : [];
    }

    /** The text of one message in Try it, as its channel shows it. */
    simBody(message) {
        return this.channelText(message.body, this.state.sim.channel);
    }
}

registry.category("actions").add("sediba_flows", SedibaFlows);
