"use client";

import { useEffect, useState } from "react";

import { ApiError, type Rule, type RuleCondition, type RuleInput, type RuleOp, type RulesResponse } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { storedPin, storePin } from "@/lib/pin";
import { type RuleMutation, useRuleMutation, useRules } from "@/lib/queries";

import { Banner, buttonClass, Card, cx, Dialog, inputClass, primaryButtonClass, SectionHead } from "./ui";
import { ReadOnlyNote } from "./ReadOnly";
import { clockMismatch, PiClockWarning, piClockText } from "./PiClock";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const OPS: RuleOp[] = ["<", "<=", ">", ">="];

const STATUS: Record<Rule["state"]["status"], { text: string; cls: string }> = {
  idle: { text: "Idle", cls: "border-border text-muted" },
  active: { text: "Active", cls: "border-accent/50 bg-accent/10 text-accent" },
  dry_run: {
    text: "Dry run: would be active",
    cls: "border-warn/50 bg-warn/10 text-warn",
  },
  restoring: { text: "Restoring", cls: "border-bad/50 bg-bad/10 text-bad" },
};

function Badge({ className, children }: { className?: string; children: React.ReactNode }) {
  return (
    <span className={cx("rounded-full border px-2 py-px text-[11px] font-semibold whitespace-nowrap", className)}>
      {children}
    </span>
  );
}

// --- text summaries ---

function conditionText(c: RuleCondition | null, data: RulesResponse): string {
  if (!c) return "";
  const m = data.metrics.find((x) => x.key === c.metric);
  const unit = m?.unit === "%" ? "%" : m?.unit ? ` ${m.unit}` : "";
  return `${m?.label ?? c.metric} ${c.op} ${c.value}${unit}`;
}

function actionText(key: string, value: number, data: RulesResponse): string {
  const a = data.actions.find((x) => x.key === key);
  if (!a) return `${key} → ${value}`;
  const v =
    a.kind === "enum" ? (a.options?.find((o) => o.value === value)?.label ?? String(value)) : `${value} ${a.unit}`;
  return `${a.label} → ${v}`;
}

function windowText(r: RuleInput): string {
  const days = r.days.length === 7 ? "Every day" : r.days.map((d) => DAYS[d]).join(", ");
  return `${days}, ${r.window_start === r.window_end ? "all day" : `${r.window_start}–${r.window_end}`}`;
}

// --- PIN-protected actions ---

function usePinned() {
  const mutation = useRuleMutation();
  const [pending, setPending] = useState<((pin: string) => RuleMutation) | null>(null);
  const [pin, setPin] = useState("");
  const [error, setError] = useState<string | null>(null);

  const run = (build: (pin: string) => RuleMutation, p: string, onDone?: () => void) => {
    setError(null);
    mutation.mutate(build(p), {
      onSuccess: () => {
        storePin(p);
        setPending(null);
        onDone?.();
      },
      onError: (e) => {
        const status = e instanceof ApiError ? e.status : 0;
        if (status === 401 || status === 423) {
          storePin(null);
          setPin("");
          setPending(() => build);
        }
        setError(e.message);
      },
    });
  };

  /** Run a change with the tab's saved PIN, or ask for one first. */
  const submit = (build: (pin: string) => RuleMutation, onDone?: () => void) => {
    const p = storedPin();
    if (p) run(build, p, onDone);
    else {
      setPin("");
      setError(null);
      setPending(() => build);
    }
  };

  const dialog = (
    <Dialog open={pending !== null} title="Control PIN" onClose={() => !mutation.isPending && setPending(null)}>
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (pending && pin) run(pending, pin);
        }}
      >
        <input
          className={inputClass}
          type="password"
          inputMode="numeric"
          autoComplete="off"
          autoFocus
          value={pin}
          onChange={(e) => setPin(e.target.value)}
          aria-label="Control PIN"
        />
        {error ? <Banner tone="bad">{error}</Banner> : null}
        <div className="flex justify-end gap-2">
          <button type="button" className={buttonClass} onClick={() => setPending(null)}>
            Cancel
          </button>
          <button type="submit" className={primaryButtonClass} disabled={!pin || mutation.isPending}>
            {mutation.isPending ? "Saving…" : "Continue"}
          </button>
        </div>
      </form>
    </Dialog>
  );
  return {
    submit,
    dialog,
    error: pending ? null : error,
    clearError: () => setError(null),
    busy: mutation.isPending,
  };
}

// --- editor ---

const BLANK: RuleInput = {
  name: "",
  window_start: "17:00",
  window_end: "19:00",
  days: [0, 1, 2, 3, 4, 5, 6],
  start_when: { metric: "soc", op: "<", value: 50 },
  stop_when: { metric: "soc", op: ">=", value: 52 },
  stop_at_window_end: false,
  max_minutes: 240,
  actions: {},
  priority: 0,
  enabled: true,
  dry_run: true,
};

function ConditionField({
  label,
  value,
  onChange,
  data,
}: {
  label: string;
  value: RuleCondition | null;
  onChange: (c: RuleCondition | null) => void;
  data: RulesResponse;
}) {
  const unit = data.metrics.find((m) => m.key === value?.metric)?.unit ?? "";
  return (
    <fieldset className="flex flex-col gap-1.5">
      <legend className="mb-1 text-sm font-medium">{label}</legend>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={value !== null}
          onChange={(e) => onChange(e.target.checked ? { metric: "soc", op: "<", value: 50 } : null)}
        />
        {value ? "When" : "No condition"}
      </label>
      {value ? (
        <div className="flex flex-wrap items-center gap-2">
          <select
            className={inputClass}
            value={value.metric}
            onChange={(e) => onChange({ ...value, metric: e.target.value })}
            aria-label={`${label} metric`}
          >
            {data.metrics.map((m) => (
              <option key={m.key} value={m.key}>
                {m.label}
              </option>
            ))}
          </select>
          <select
            className={inputClass}
            value={value.op}
            onChange={(e) => onChange({ ...value, op: e.target.value as RuleOp })}
            aria-label={`${label} comparison`}
          >
            {OPS.map((o) => (
              <option key={o}>{o}</option>
            ))}
          </select>
          <input
            type="number"
            className={cx(inputClass, "w-24 text-right")}
            value={value.value}
            onChange={(e) => onChange({ ...value, value: Number(e.target.value) })}
            aria-label={`${label} value`}
          />
          <span className="text-xs text-muted">{unit}</span>
        </div>
      ) : null}
    </fieldset>
  );
}

function Editor({
  data,
  initial,
  ruleId,
  onClose,
}: {
  data: RulesResponse;
  initial: RuleInput;
  ruleId: number | null;
  onClose: () => void;
}) {
  const [r, setR] = useState<RuleInput>(initial);
  const pinned = usePinned();
  const set = (patch: Partial<RuleInput>) => setR((cur) => ({ ...cur, ...patch }));
  const unused = data.actions.filter((a) => !(a.key in r.actions));

  const save = () =>
    pinned.submit(
      (pin) => (ruleId === null ? { kind: "create", rule: r, pin } : { kind: "update", id: ruleId, rule: r, pin }),
      onClose,
    );

  return (
    <Dialog open wide title={ruleId === null ? "New rule" : `Edit ${initial.name}`} onClose={onClose}>
      <form
        className="flex flex-col gap-4 text-sm"
        onSubmit={(e) => {
          e.preventDefault();
          save();
        }}
      >
        <label className="flex flex-col gap-1">
          <span className="font-medium">Name</span>
          <input className={inputClass} value={r.name} onChange={(e) => set({ name: e.target.value })} maxLength={60} />
        </label>

        <fieldset className="flex flex-col gap-2">
          <legend className="mb-1 font-medium">When it may start</legend>
          <div className="flex flex-wrap gap-1.5">
            {DAYS.map((d, i) => {
              const on = r.days.includes(i);
              return (
                <button
                  key={d}
                  type="button"
                  aria-pressed={on}
                  className={
                    on
                      ? buttonClass
                          .replace("border-border bg-surface", "border-accent bg-accent/15")
                          .replace("text-fg", "text-accent")
                      : buttonClass
                  }
                  onClick={() =>
                    set({
                      days: on ? r.days.filter((x) => x !== i) : [...r.days, i].sort((a, b) => a - b),
                    })
                  }
                >
                  {d}
                </button>
              );
            })}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="time"
              className={inputClass}
              value={r.window_start}
              onChange={(e) => set({ window_start: e.target.value })}
              aria-label="Window start"
            />
            to
            <input
              type="time"
              className={inputClass}
              value={r.window_end}
              onChange={(e) => set({ window_end: e.target.value })}
              aria-label="Window end"
            />
            <span className="text-xs text-muted">Same time twice = all day. Pi time: {data.now}</span>
          </div>
        </fieldset>

        <div className="grid gap-4 sm:grid-cols-2">
          <ConditionField label="Start" value={r.start_when} onChange={(c) => set({ start_when: c })} data={data} />
          <ConditionField label="Stop" value={r.stop_when} onChange={(c) => set({ stop_when: c })} data={data} />
        </div>

        <fieldset className="flex flex-col gap-2">
          <legend className="mb-1 font-medium">Set on the inverter while active</legend>
          {Object.entries(r.actions).map(([key, value]) => {
            const a = data.actions.find((x) => x.key === key);
            if (!a) return null;
            return (
              <div key={key} className="flex flex-wrap items-center gap-2">
                <span className="min-w-48 flex-1">{a.label}</span>
                {a.kind === "enum" ? (
                  <select
                    className={inputClass}
                    value={value}
                    onChange={(e) =>
                      set({
                        actions: {
                          ...r.actions,
                          [key]: Number(e.target.value),
                        },
                      })
                    }
                    aria-label={a.label}
                  >
                    {a.options?.map((o) => (
                      <option key={o.value} value={o.value}>
                        {o.label}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span className="inline-flex items-center gap-1.5">
                    <input
                      type="number"
                      className={cx(inputClass, "w-24 text-right")}
                      value={value}
                      min={a.min}
                      max={a.max}
                      step={a.step}
                      onChange={(e) =>
                        set({
                          actions: {
                            ...r.actions,
                            [key]: Number(e.target.value),
                          },
                        })
                      }
                      aria-label={a.label}
                    />
                    <span className="text-xs text-muted">{a.unit}</span>
                  </span>
                )}
                <button
                  type="button"
                  className={buttonClass}
                  onClick={() => {
                    const next = { ...r.actions };
                    delete next[key];
                    set({ actions: next });
                  }}
                  aria-label={`Remove ${a.label}`}
                >
                  Remove
                </button>
              </div>
            );
          })}
          {unused.length ? (
            <select
              className={cx(inputClass, "self-start")}
              value=""
              onChange={(e) => {
                const a = data.actions.find((x) => x.key === e.target.value);
                if (!a) return;
                const v = a.kind === "enum" ? (a.options?.[0]?.value ?? 0) : (a.value ?? a.min ?? 0);
                set({ actions: { ...r.actions, [a.key]: v } });
              }}
              aria-label="Add a setting"
            >
              <option value="">+ Add a setting…</option>
              {unused.map((a) => (
                <option key={a.key} value={a.key}>
                  {a.label}
                </option>
              ))}
            </select>
          ) : null}
          <p className="text-xs text-muted">
            Mains only charges the battery while the load runs on mains: to charge from the grid, set Output source
            priority to UTI <em>and</em> Charger source priority to CUB or SNU. Previous values are put back when the
            rule ends.
          </p>
        </fieldset>

        <fieldset className="grid gap-3 sm:grid-cols-2">
          <legend className="mb-1 font-medium">Limits</legend>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={r.stop_at_window_end}
              onChange={(e) => set({ stop_at_window_end: e.target.checked })}
            />
            Also stop when the window ends
          </label>
          <label className="flex items-center gap-2">
            Stop after at most
            <input
              type="number"
              className={cx(inputClass, "w-20 text-right")}
              value={r.max_minutes}
              min={5}
              max={1440}
              onChange={(e) => set({ max_minutes: Math.round(Number(e.target.value)) })}
              aria-label="Maximum minutes"
            />
            min
          </label>
          <label className="flex items-center gap-2">
            Priority
            <input
              type="number"
              className={cx(inputClass, "w-20 text-right")}
              value={r.priority}
              onChange={(e) => set({ priority: Math.round(Number(e.target.value)) })}
              aria-label="Priority"
            />
            <span className="text-xs text-muted">higher wins a shared setting</span>
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={r.dry_run} onChange={(e) => set({ dry_run: e.target.checked })} />
            Dry run (only log what it would do)
          </label>
        </fieldset>

        {pinned.error ? <Banner tone="bad">{pinned.error}</Banner> : null}
        <div className="flex justify-end gap-2">
          <button type="button" className={buttonClass} onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className={primaryButtonClass} disabled={pinned.busy || !r.name.trim()}>
            {pinned.busy ? "Saving…" : "Save rule"}
          </button>
        </div>
      </form>
      {pinned.dialog}
    </Dialog>
  );
}

// --- list ---

function input(r: Rule): RuleInput {
  const { name, window_start, window_end, days, start_when, stop_when, stop_at_window_end, max_minutes } = r;
  const { actions, priority, enabled, dry_run } = r;
  return {
    name,
    window_start,
    window_end,
    days,
    start_when,
    stop_when,
    stop_at_window_end,
    max_minutes,
    actions,
    priority,
    enabled,
    dry_run,
  };
}

function RuleRow({
  rule,
  data,
  onEdit,
  submit,
  busy,
}: {
  rule: Rule;
  data: RulesResponse;
  onEdit: () => void;
  submit: ReturnType<typeof usePinned>["submit"];
  busy: boolean;
}) {
  const st = rule.state;
  const status = STATUS[st.status];
  const toggle = (patch: Partial<RuleInput>) =>
    submit((pin) => ({
      kind: "update",
      id: rule.id,
      rule: { ...input(rule), ...patch },
      pin,
    }));
  const disabled = !data.writable || busy;

  return (
    <div className="flex flex-col gap-2 border-b border-border py-3 last:border-0">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold">{rule.name}</span>
        {!rule.enabled ? (
          <Badge className="border-border text-muted">Off</Badge>
        ) : (
          <Badge className={status.cls}>
            {status.text}
            {st.since && st.status !== "idle" ? ` since ${fmtTime(st.since)}` : ""}
          </Badge>
        )}
        {rule.dry_run ? <Badge className="border-warn/40 text-warn">Dry run</Badge> : null}
        {rule.enabled && rule.window_open ? <Badge className="border-border text-muted">Window open</Badge> : null}
        <div className="ml-auto flex flex-wrap gap-1.5">
          <button type="button" className={buttonClass} disabled={disabled} onClick={onEdit}>
            Edit
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={disabled}
            onClick={() => toggle({ dry_run: !rule.dry_run })}
          >
            {rule.dry_run ? "Go live" : "Back to dry run"}
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={disabled}
            onClick={() => toggle({ enabled: !rule.enabled })}
          >
            {rule.enabled ? "Turn off" : "Turn on"}
          </button>
          <button
            type="button"
            className={buttonClass.replace("text-fg", "text-bad")}
            disabled={disabled}
            onClick={() => submit((pin) => ({ kind: "delete", id: rule.id, pin }))}
          >
            Delete
          </button>
        </div>
      </div>
      <div className="text-xs text-muted">
        {windowText(rule)}
        {rule.start_when ? ` · start when ${conditionText(rule.start_when, data)}` : ""}
        {rule.stop_when ? ` · stop when ${conditionText(rule.stop_when, data)}` : ""}
        {rule.stop_at_window_end ? " or at the window's end" : ""} · at most {rule.max_minutes} min
      </div>
      <div className="text-xs">
        {Object.entries(rule.actions)
          .map(([k, v]) => actionText(k, v, data))
          .join(" · ")}
      </div>
      {st.note ? (
        <div className={cx("text-xs", st.status === "restoring" ? "text-bad" : "text-muted")}>{st.note}</div>
      ) : null}
    </div>
  );
}

export function Rules() {
  const { data, isError, error } = useRules();
  const [editing, setEditing] = useState<{
    initial: RuleInput;
    id: number | null;
  } | null>(null);
  const pinned = usePinned();
  const [hasPin, setHasPin] = useState(false);
  useEffect(() => setHasPin(!!storedPin()), [editing, pinned.busy]);

  return (
    <Card>
      <SectionHead title="Automation rules">
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
          {data ? <span>Pi time {piClockText(data)}</span> : null}
          {hasPin ? (
            <button
              type="button"
              className={buttonClass}
              onClick={() => {
                storePin(null);
                setHasPin(false);
              }}
            >
              Forget PIN
            </button>
          ) : null}
        </div>
      </SectionHead>

      {isError ? <Banner tone="bad">Could not load rules: {error.message}</Banner> : null}
      {data && clockMismatch(data) ? (
        <div className="mb-3">
          <PiClockWarning clock={data} />
        </div>
      ) : null}
      {data && !data.writable ? (
        <div className="mb-3">
          <Banner tone="warn">
            {data.read_only_reason === "address" ? (
              <>
                <ReadOnlyNote reason="address" client={data.client} what="Rules" /> Rules that are already live keep
                running on the Pi.
              </>
            ) : (
              <>
                Inverter control is read-only (no <code>[control] pin</code> configured), so rules can&apos;t change
                anything.
              </>
            )}
          </Banner>
        </div>
      ) : null}
      {pinned.error ? (
        <div className="mb-3">
          <Banner tone="bad">{pinned.error}</Banner>
        </div>
      ) : null}
      {data?.invalid.map((x) => (
        <div key={x.id} className="mb-3">
          <Banner tone="bad">
            Rule {x.id} is invalid and doesn&apos;t run: {x.error}
          </Banner>
        </div>
      ))}

      {!data ? (
        <p className="text-xs text-muted">Loading…</p>
      ) : (
        <>
          {data.rules.length ? (
            data.rules.map((r) => (
              <RuleRow
                key={r.id}
                rule={r}
                data={data}
                busy={pinned.busy}
                submit={pinned.submit}
                onEdit={() => setEditing({ initial: input(r), id: r.id })}
              />
            ))
          ) : (
            <p className="py-2 text-sm text-muted">No rules yet. Start from a template below.</p>
          )}

          <div className="mt-4 flex flex-col gap-2">
            <h3 className="text-sm font-semibold">Add a rule</h3>
            <div className="grid gap-2 sm:grid-cols-3">
              {data.templates.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  disabled={!data.writable}
                  className="cursor-pointer rounded-lg border border-border p-3 text-left hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
                  onClick={() => setEditing({ initial: { ...t.rule }, id: null })}
                >
                  <div className="font-medium">{t.title}</div>
                  <div className="text-xs text-muted">{t.summary}</div>
                </button>
              ))}
              <button
                type="button"
                disabled={!data.writable}
                className="cursor-pointer rounded-lg border border-dashed border-border p-3 text-left hover:border-accent disabled:cursor-not-allowed disabled:opacity-50"
                onClick={() => setEditing({ initial: { ...BLANK }, id: null })}
              >
                <div className="font-medium">Blank rule</div>
                <div className="text-xs text-muted">Build your own: window, start and stop, settings.</div>
              </button>
            </div>
            <p className="text-xs text-muted">
              New rules start in dry run: they only log what they would do (see Events → Rules) until you choose Go
              live. Rules are checked every {data.timing.tick_s} s; a rule stays on at least{" "}
              {data.timing.min_active_s / 60} min and waits {data.timing.min_idle_s / 60} min before starting again, so
              it can&apos;t flap. If you change a setting a rule controls, the rule steps back for the rest of its
              window.
            </p>
          </div>
        </>
      )}

      {editing && data ? (
        <Editor data={data} initial={editing.initial} ruleId={editing.id} onClose={() => setEditing(null)} />
      ) : null}
      {pinned.dialog}
    </Card>
  );
}
