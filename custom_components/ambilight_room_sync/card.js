const DOMAIN = "ambilight_room_sync";
const PRESETS = { movie: "Movie", game: "Game", chill: "Chill" };
const TRANSPORTS = {standard: "Standard", zha_fast: "ZHA Fast", zha_streaming: "ZHA Streaming (experimental)"};
const RESPONSE_CONTROLS = [
  ["Flash rise", "flash_rise_ms"],
  ["Flash fade", "smoothing_ms"],
  ["Target update rate", "update_rate"],
  ["Screen color strength", "color_strength"],
  ["Color smoothing", "color_smoothing_ms"],
  ["Spatial mix", "spatial_mix"],
  ["Position drift", "spatial_drift"],
];
const SOURCES = {
  default: "Use room color source",
  spatial: "Use position",
  average: "Room average",
  left: "Left edge",
  top: "Top edge",
  right: "Right edge",
  bottom: "Bottom edge",
};
const POSITIONS = [
  ["Unplaced", 0, 1], ["TV left", -1, 0], ["TV center", 0, 0],
  ["TV right", 1, 0], ["Couch left", -1, 0.65], ["Couch center", 0, 0.65],
  ["Couch right", 1, 0.65],
];

class AmbilightRoomCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.editing = false;
    this.error = "";
    this.signature = "";
    this.openPanels = new Set();
  }

  disconnectedCallback() {
    this.sliderPointer?.abort();
    this.responseObserver?.disconnect();
    clearTimeout(this.diagnosticsTimer);
    this.dragging = false;
  }

  getCardSize() {
    return 9;
  }

  getGridOptions() {
    return { columns: 12, rows: "auto", min_columns: 6 };
  }

  endInteraction() {
    this.dragging = false;
    this.hass = this._hass;
  }

  setConfig(config) {
    this.entity = config.entity || "switch.ambilight_room_sync";
  }

  set hass(hass) {
    this._hass = hass;
    const state = hass.states[this.entity];
    const names = state?.attributes.lights?.map(id => hass.states[id]?.attributes.friendly_name);
    const signature = JSON.stringify([state?.state, state?.attributes, names, RESPONSE_CONTROLS.map(([, key]) => hass.states[state?.attributes.response_controls?.[key]]?.state)]);
    if (signature !== this.signature && !this.dragging) {
      this.signature = signature;
      this.render();
    }
  }

  async call(service, data = {}) {
    try {
      await this._hass.callService(DOMAIN, service, data);
      if (this.error) {
        this.error = "";
        this.render();
      }
    } catch (error) {
      this.error = error.message || "Home Assistant could not apply the change.";
      this.render();
    }
  }

  element(tag, text, parent, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    if (parent) parent.append(node);
    return node;
  }

  button(label, parent, action, pressed) {
    const button = this.element("button", label, parent);
    button.type = "button";
    button.onclick = action;
    if (pressed !== undefined) button.setAttribute("aria-pressed", String(pressed));
    return button;
  }

  picker(parent, label, options, selected, change) {
    const field = this.element("label", label, parent);
    const select = this.element("select", "", field);
    for (const [value, title] of options) {
      const option = this.element("option", title, select);
      option.value = value;
    }
    select.value = selected;
    select.onchange = () => change(select.value);
  }

  disclosure(parent, key, label) {
    const panel = this.element("details", "", parent, "disclosure");
    panel.open = this.openPanels.has(key);
    this.element("summary", label, panel);
    panel.ontoggle = () => {
      if (panel.open) this.openPanels.add(key);
      else this.openPanels.delete(key);
    };
    return panel;
  }

  render() {
    const root = this.shadowRoot;
    clearTimeout(this.diagnosticsTimer);
    this.responseObserver?.disconnect();
    root.replaceChildren();
    const style = this.element("style", "", root);
    style.textContent = `
      ha-card { display: block; min-width: 0; padding: clamp(14px, 3vw, 22px); }
      h2, h3 { margin: 0; font-size: 1.1rem; }
      header, .actions, .light { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
      header { justify-content: space-between; }
      .actions { margin: 10px 0; }
      .hero { display: grid; gap: 12px; }
      .hero > .actions { margin: 0; }
      .presets { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
      .presets button { width: 100%; }
      .hero label { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
      .hero select { max-width: 100%; }
      .disclosure { border-top: 1px solid var(--divider-color); margin-top: 14px; padding-top: 12px; }
      .disclosure summary { cursor: pointer; min-height: 32px; }
      .diagnostics { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 8px; margin: 0; }
      .diagnostics div { padding: 8px; border-radius: 8px; background: var(--secondary-background-color); }
      .diagnostics dt { color: var(--secondary-text-color); font-size: .79em; }
      .diagnostics dd { margin: 4px 0 0; font-variant-numeric: tabular-nums; }
      .legend { margin: 4px 0 12px; font-size: .8rem; color: var(--secondary-text-color); }
      button, select { font: inherit; border: 1px solid var(--divider-color);
        border-radius: 12px; color: var(--primary-text-color); background: var(--card-background-color);
        padding: 8px 12px; min-height: 36px; }
      button { cursor: pointer; }
      button[aria-pressed="true"] { border-color: var(--primary-color); color: var(--primary-color); }
      .status { color: var(--secondary-text-color); }
      .fade { display: grid; gap: 5px; margin: 14px 0; }
      .response { margin-top: 20px; }
      .response canvas { display: block; width: 100%; height: clamp(150px, 30vw, 220px); }
      .response label { grid-template-columns: 1fr auto; }
      .response input { grid-column: 1 / -1; }
      .response output { color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
      .fade input { width: 100%; margin: 0; accent-color: var(--primary-color); }
      .ends { display: flex; justify-content: space-between; color: var(--secondary-text-color); font-size: .8rem; }
      .layout { margin-top: 16px; }
      .map { position: relative; height: 190px; margin: 8px 0; border-radius: 16px;
        border: 1px solid var(--divider-color); background: var(--secondary-background-color); }
      .fixture { position: absolute; left: 50%; transform: translateX(-50%); pointer-events: none;
        padding: 5px 16px; border-radius: 8px; background: var(--card-background-color); }
      .tv { top: 5%; } .couch { top: 64%; }
      .marker { position: absolute; transform: translate(-50%, -50%); font-size: .76rem;
        max-width: 32%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      .editing .marker { cursor: grab; touch-action: none; }
      .light { padding: 8px 0; border-bottom: 1px solid var(--divider-color); }
      .light label { display: grid; gap: 2px; font-size: .78rem; min-width: 0; }
      .light select { max-width: 100%; }
      .light .enabled { display: flex; align-items: center; gap: 8px; font-size: inherit; margin-right: auto; }
      .light input { accent-color: var(--primary-color); }
      button:focus-visible, select:focus-visible, input:focus-visible { outline: 2px solid var(--primary-color); }
    `;
    const card = this.element("ha-card", "", root);
    const state = this._hass?.states[this.entity];
    if (!state?.attributes.lights) {
      this.element("div", "AmbiRelay is unavailable.", card);
      return;
    }
    const { lights, layout = {}, preset, preset_modified: modified,
      preview_active: preview, source_active: sourceActive, transport = "standard" } = state.attributes;
    const hero = this.element("section", "", card, "hero");
    const header = this.element("header", "", hero);
    this.element("h2", "AmbiRelay", header);
    const statusText = preview ? "Preview running" : state.state === "on"
      ? sourceActive ? "Following TV" : "Waiting for TV" : "Off";
    const status = this.element("span", statusText, header, "status");
    status.setAttribute("role", "status");
    const presets = this.element("div", "", hero, "presets");
    for (const [key, title] of Object.entries(PRESETS)) {
      this.button(title, presets, () => this.call("apply_preset", { preset: key }), preset === key);
    }
    const actions = this.element("div", "", hero, "actions");
    this.button(preview ? "Stop preview" : "Try for 5 seconds", actions,
      () => this.call(preview ? "stop_preview" : "start_preview"));
    if (modified) {
      this.button(`Save changes to ${PRESETS[preset]}`, actions,
        () => this.call("save_preset", { preset }));
    } else if (preset === "custom") {
      for (const [key, title] of Object.entries(PRESETS)) {
        this.button("Save as " + title, actions,
          () => this.call("save_preset", { preset: key }));
      }
    }
    if (this.error) this.element("div", this.error, card).setAttribute("role", "alert");
    if (state.attributes.white_override) {
      this.button("Use shared white temperature", actions, () => this.call("use_shared_white"));
    }
    this.picker(hero, "Transport", Object.entries(TRANSPORTS), transport,
      value => this.call("set_transport", {transport: value}));
    this.renderResponse(this.disclosure(card, "response", "Fine-tune response"));
    this.renderLayout(this.disclosure(card, "layout", "Room layout"), lights, layout);
    this.renderDiagnostics(card, transport);
  }

  renderDiagnostics(card, transport) {
    const panel = this.disclosure(card, "diagnostics", "Live diagnostics");
    const summary = this.element("p", "", panel, "legend");
    const stats = this.element("dl", "", panel, "diagnostics");
    const fallback = this.element("p", "", panel, "legend");
    let refreshing = false;
    const refresh = async () => {
      if (!panel.open || !panel.isConnected || refreshing) return;
      refreshing = true;
      try {
        const {response: data} = await this._hass.callWS({
          type: "call_service", domain: DOMAIN, service: "transport_diagnostics", return_response: true,
        });
        if (!panel.open || !panel.isConnected) return;
        const send = data.direct_send_duration_ms;
        const standard = data.standard_timing;
        const direct = data.direct_command_counts;
        const modes = Object.entries(data.effective_modes);
        summary.textContent = modes.length
          ? (data.running ? "" : "Last run · ") +
            modes.map(([key, count]) => `${TRANSPORTS[key] || key} · ${count} lights`).join(" / ")
          : data.running ? "Waiting for light updates" : `Idle · ${TRANSPORTS[transport]}`;
        stats.replaceChildren();
        const show = (name, value) => {
          const item = this.element("div", "", stats);
          this.element("dt", name, item);
          this.element("dd", String(value), item);
        };
        show("TV or preview", `${data.source_rate} samples/s`);
        if (transport !== "standard" || send.samples) {
          show("Direct throughput", `${(data.level_rate + data.color_rate).toFixed(1)} commands/s`);
          show("Brightness / colour", `${data.level_rate} / ${data.color_rate} per second`);
          show("Send P95", send.samples ? `${Math.round(send.p95)} ms` : "—");
          show("Target age P95", data.direct_target_age_ms.samples
            ? `${Math.round(data.direct_target_age_ms.p95)} ms` : "—");
          show("Coalesced targets", direct.coalesced || 0);
        }
        if (transport === "standard" || standard.samples) {
          show("HA service throughput", `${data.standard_rate} calls/s`);
          show("HA service P95", standard.samples ? `${Math.round(standard.p95)} ms` : "—");
        }
        show("Failed attempts", (direct.failed || 0) + (data.standard_counts.failed || 0));
        fallback.textContent = data.fallbacks.join(" · ");
      } catch {
        if (panel.isConnected) summary.textContent = "Transport diagnostics unavailable";
      } finally {
        refreshing = false;
        if (panel.open && panel.isConnected) this.diagnosticsTimer = setTimeout(refresh, 2000);
      }
    };
    panel.ontoggle = () => {
      clearTimeout(this.diagnosticsTimer);
      if (panel.open) {
        this.openPanels.add("diagnostics");
        refresh();
      } else {
        this.openPanels.delete("diagnostics");
      }
    };
    if (panel.open) refresh();
  }

  renderResponse(card) {
    const entities = this._hass.states[this.entity]?.attributes.response_controls || {};
    const controls = RESPONSE_CONTROLS.map(([label, key]) => {
      const entity = entities[key];
      return { label, entity, state: this._hass.states[entity] };
    });
    if (controls.some(({ state }) => !state || !Number.isFinite(Number(state.state)))) return;
    const section = this.element("section", "", card, "response");
    const canvas = this.element("canvas", "", section);
    canvas.setAttribute("role", "img");
    const config = this._hass.states[this.entity].attributes;
    const model = config.response_model || {};
    const participates = config.lights.filter(entity => config.layout?.[entity]?.included !== false).length;
    const direct = config.transport && config.transport !== "standard";
    this.element("p", direct
      ? "Solid · filtered brightness   Dashed · estimated brightness-only output"
      : "Solid · filtered brightness   Dots · sampled targets", section, "legend");

    const redraw = () => {
      const [rise, fade, rate] = controls.map(({ input }) => Number(input.value));
      const cap = direct ? Math.min(rate, model.level_rate || rate,
        (model.command_budget || rate) / Math.max(participates, 1)) : 0;
      canvas.setAttribute("aria-label",
        `Simulated brightness. Rise ${rise} ms, fade ${fade} ms, ${rate} target samples per second.` +
        (direct ? ` Estimated command limit ${cap.toFixed(1)} per second; transition ${model.transition || 0} ms.` : ""));
      this.drawResponse(canvas, rise, fade, rate, cap, model);
    };
    let panel = section;
    for (const control of controls) {
      const { label, entity, state } = control;
      if (label === "Spatial mix") {
        panel = this.element("section", "", card, "response");
        this.element("h3", "Spatial balance", panel);
        this.element("p", "Spatial mix blends room average (0%) with lamp positions (100%). Position drift moves the sampled positions slowly together. Both apply in Spatial mode.", panel, "status");
      }
      const row = this.element("label", "", panel, "fade");
      this.element("span", label, row);
      const output = this.element("output", "", row);
      const slider = control.input = this.element("input", "", row);
      slider.type = "range";
      slider.min = state.attributes.min;
      slider.max = state.attributes.max;
      slider.step = state.attributes.step;
      slider.value = state.state;
      slider.setAttribute("aria-label", label);
      const showValue = () => {
        output.value = slider.value + " " + state.attributes.unit_of_measurement;
      };
      showValue();
      let committing = false;
      let pressed = false;
      const finish = () => {
        if (!pressed && !committing) this.endInteraction();
      };
      slider.onpointerdown = event => {
        if (event.button !== 0 || pressed) return;
        this.sliderPointer?.abort();
        const listener = this.sliderPointer = new AbortController();
        const pointerId = event.pointerId;
        pressed = this.dragging = true;
        const release = event => {
          if (event.pointerId !== pointerId) return;
          listener.abort();
          pressed = false;
          requestAnimationFrame(finish);
        };
        window.addEventListener("pointerup", release, {capture: true, signal: listener.signal});
        window.addEventListener("pointercancel", release, {capture: true, signal: listener.signal});
        window.addEventListener("blur", () => {
          listener.abort();
          pressed = false;
          finish();
        }, {once: true, signal: listener.signal});
      };
      slider.oninput = () => {
        showValue();
        redraw();
      };
      slider.onchange = async () => {
        committing = this.dragging = true;
        try {
          await this._hass.callService("number", "set_value", {entity_id: entity, value: Number(slider.value)});
        } catch (error) {
          this.error = error.message || "Could not set flash response.";
        } finally {
          committing = false;
          finish();
          if (this.error && !pressed) this.render();
        }
      };
    }
    this.responseObserver = new ResizeObserver(redraw);
    this.responseObserver.observe(canvas);
    requestAnimationFrame(redraw);
  }

  drawResponse(canvas, rise, fade, rate, dispatchCap, model) {
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!width || !height) return;
    const scale = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    const style = getComputedStyle(this);
    const primary = style.getPropertyValue("--primary-color").trim() || "#3184d6";
    const detail = style.getPropertyValue("--secondary-text-color").trim() || "#777";
    const pulse = 500;
    const duration = Math.max(2000, Math.ceil((pulse + 4 * fade) / 1000) * 1000);
    const left = 42;
    const right = width - 18;
    const top = 14;
    const bottom = height - 23;
    const x = time => left + time / duration * (right - left);
    const y = level => bottom - level * (bottom - top);
    const blendSmooth = (mid, current, target, elapsed, response) => {
      if (response <= 0) return [target, target];
      if (elapsed <= 0) return [mid, current];
      const u = elapsed / (response / 1.8);
      const decay = Math.exp(-u);
      return [
        target + (mid - target) * decay,
        target + ((current - target) + (mid - target) * u) * decay,
      ];
    };

    ctx.clearRect(0, 0, width, height);
    ctx.font = "12px system-ui";
    ctx.fillStyle = detail;
    ctx.strokeStyle = detail;
    ctx.globalAlpha = .4;
    ctx.beginPath();
    ctx.moveTo(left, top);
    ctx.lineTo(left, bottom);
    ctx.lineTo(right, bottom);
    ctx.moveTo(x(pulse), top);
    ctx.lineTo(x(pulse), bottom);
    ctx.stroke();
    ctx.globalAlpha = 1;
    ctx.fillText(`${model.maximum ?? 100}%`, 8, top + 8);
    ctx.fillText(`${model.minimum ?? 0}%`, 8, bottom);
    for (const [time, label] of [[0, "0 s"], [pulse, "0.5 s"], [duration / 2, duration / 2000 + " s"], [duration, duration / 1000 + " s"]]) {
      ctx.fillText(label, x(time) - (time === duration ? 12 : 0), bottom + 17);
    }

    ctx.strokeStyle = primary;
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(x(0), y(0));
    let curveMid = 0;
    let curveLevel = 0;
    for (let time = 5; time <= duration; time += 5) {
      const target = time <= pulse ? 1 : 0;
      const response = target >= curveLevel ? rise : fade;
      [curveMid, curveLevel] = blendSmooth(curveMid, curveLevel, target, 5, response);
      ctx.lineTo(x(time), y(curveLevel));
    }
    ctx.stroke();
    ctx.fillStyle = primary;
    // Show samples of the model, with the input evaluated at the target cadence.
    const interval = 1000 / rate;
    let sampleMid = 0;
    let sample = 0;
    let nextDispatch = 0;
    let transitionStarted = 0;
    let previous = 0;
    let targetLevel = 0;
    const transition = model.transition || 0;
    const outputAt = time => transition ? previous + (targetLevel - previous) *
      Math.min(1, (time - transitionStarted) / transition) : targetLevel;
    const heldPoints = [[0, 0]];
    for (let time = interval; time <= duration; time += interval) {
      const target = time < pulse ? 1 : 0;
      const response = target >= sample ? rise : fade;
      [sampleMid, sample] = blendSmooth(sampleMid, sample, target, interval, response);
      if (dispatchCap && time >= nextDispatch) {
        if (transition && transitionStarted + transition < time) {
          heldPoints.push([transitionStarted + transition, targetLevel]);
        }
        previous = outputAt(time);
        heldPoints.push([time, previous]);
        targetLevel = sample;
        transitionStarted = time;
        if (!transition) heldPoints.push([time, sample]);
        nextDispatch = time + 1000 / dispatchCap;
      }
      if (dispatchCap) continue;
      ctx.beginPath();
      ctx.arc(x(time), y(sample), 4, 0, 2 * Math.PI);
      ctx.fill();
    }
    if (dispatchCap) {
      if (transition && transitionStarted + transition < duration) {
        heldPoints.push([transitionStarted + transition, targetLevel]);
      }
      heldPoints.push([duration, outputAt(duration)]);
      ctx.strokeStyle = detail;
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 5]);
      ctx.beginPath();
      for (const [time, value] of heldPoints) ctx.lineTo(x(time), y(value));
      ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  renderLayout(card, lights, layout) {
    const header = this.element("header", "", card, "layout");
    this.element("h3", "Lights in sync", header);
    this.button(this.editing ? "Done" : "Edit layout", header, () => {
      this.editing = !this.editing;
      this.render();
    }, this.editing);
    if (this.editing) this.element("p", "Choose a position below or drag a placed light.", card);
    const map = this.element("div", "", card, this.editing ? "map editing" : "map");
    this.element("span", "TV", map, "fixture tv");
    this.element("span", "Couch", map, "fixture couch");
    for (const entity of lights) {
      const name = this._hass.states[entity]?.attributes.friendly_name || entity;
      const place = layout[entity] || {};
      const included = place.included !== false;
      const change = data => this.call("set_light_layout", { entity_id: entity, ...data });
      if (place.x !== undefined && place.y !== undefined) {
        const marker = this.button(name, map, () => {
          if (!this.editing) change({ included: !included });
        }, included);
        marker.className = "marker";
        marker.style.left = `${50 + 34 * place.x}%`;
        marker.style.top = `${20 + 67 * place.y}%`;
        if (this.editing) {
          let pointer = null;
          const coordinates = event => {
            const rect = map.getBoundingClientRect();
            const x = place.x + (event.clientX - pointer.x) / (rect.width * .34);
            const y = place.y + (event.clientY - pointer.y) / (rect.height * .67);
            return {
              x: Math.max(-1, Math.min(1, x)),
              y: Math.max(0, Math.min(1, y)),
            };
          };
          marker.onpointerdown = event => {
            if (event.button !== 0 || pointer) return;
            pointer = { id: event.pointerId, x: event.clientX, y: event.clientY };
            this.dragging = true;
            marker.setPointerCapture(event.pointerId);
          };
          marker.onpointermove = event => {
            if (pointer?.id !== event.pointerId) return;
            const { x, y } = coordinates(event);
            marker.style.left = (50 + 34 * x) + "%";
            marker.style.top = (20 + 67 * y) + "%";
          };
          marker.onpointercancel = () => {
            pointer = null;
            this.endInteraction();
            this.render();
          };
          marker.onpointerup = event => {
            if (pointer?.id !== event.pointerId) return;
            const moved = Math.hypot(event.clientX - pointer.x, event.clientY - pointer.y) >= 4;
            const { x, y } = coordinates(event);
            pointer = null;
            this.endInteraction();
            if (moved) change({ x: Number(x.toFixed(2)), y: Number(y.toFixed(2)) });
            else this.render();
          };
        }
      }
      const row = this.element("div", "", card, "light");
      const label = this.element("label", "", row, "enabled");
      const checkbox = this.element("input", "", label);
      checkbox.type = "checkbox";
      checkbox.checked = included;
      checkbox.onchange = () => change({ included: checkbox.checked });
      this.element("span", name, label);
      if (this.editing) {
        const index = POSITIONS.findIndex(([, x, y]) => place.x === x && place.y === y);
        const positions = POSITIONS.map(([title], id) => [String(id), title]);
        if (index < 0 && place.x !== undefined) positions.push(["custom", "Custom position"]);
        this.picker(row, "Position", positions, index >= 0 ? String(index) :
          place.x === undefined ? "0" : "custom", value => {
          if (value === "custom") return;
          const [, x, y] = POSITIONS[Number(value)];
          change({ x, y, unplaced: value === "0" });
        });
        this.picker(row, "Color", Object.entries(SOURCES), place.source || "default",
          source => change({ source }));
      }
    }
  }
}

if (!customElements.get("ambilight-room-card")) {
  customElements.define("ambilight-room-card", AmbilightRoomCard);
}
