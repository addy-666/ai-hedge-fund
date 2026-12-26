import { useEffect, useState } from "react";
import { ApiError } from "../api/client";
import { useConfig, useConfigToggles, useConfigVersions, useSaveConfig, useSaveConfigToggles } from "../api/queries";
import type { ConfigTogglesIn, ConfigTogglesOut, FieldError } from "../api/types";
import { ReauthDialog } from "../components/ReauthDialog";
import { Button, Card, Loading, Table, Td } from "../components/ui";
import { utc } from "../lib/format";

type ToggleKey = keyof ConfigTogglesOut;

type ToggleDef = {
  key: ToggleKey;
  label: string;
  path: string;
  desc: string;
  badge?: string;
  danger?: boolean;
};

const TOGGLE_GROUPS: { title: string; items: ToggleDef[] }[] = [
  {
    title: "Protection (cap-only, never upsizes)",
    items: [
      { key: "decay_enabled", label: "Decay monitor & hibernation", path: "protection.decay_enabled", desc: "CUSUM / Page-Hinkley / slippage-drift throttling and hibernation ladder (12.6)." },
      { key: "crisis_brake_enabled", label: "Crisis heat brake", path: "protection.crisis_brake_enabled", desc: "Scales gross risk down on correlation, spread, or swap spikes (13.4)." },
      { key: "allocator_enabled", label: "Risk parity & regime allocator", path: "protection.allocator_enabled", desc: "Inverse-vol correlation-shrunk weights and bounded Bayesian regime tilts (13.5)." },
      { key: "macro_officer_enabled", label: "Macro Risk Officer", path: "protection.macro_officer_enabled", desc: "Non-directional calendar risk officer with currency blackout support (13.6).", badge: "LLM key" },
      { key: "incubation_enabled", label: "SHADOW_E2 incubation registry", path: "protection.incubation_enabled", desc: "Tracks E1 survivors in forward shadow confirmation before human approval (13.3)." },
      { key: "copilot_enabled", label: "Ops Co-Pilot (read-only)", path: "protection.copilot_enabled", desc: "Secret-redacted daily briefings and deterministic telemetry Q&A on System (13.7)." },
    ],
  },
  {
    title: "Shadow explorer",
    items: [
      { key: "freeform_shadow_enabled", label: "SHADOW_FREEFORM analyst", path: "strategy.freeform_shadow_enabled", desc: "Open-ended exploratory analyst in shadow only; never sends orders (13.8).", badge: "LLM key" },
      { key: "freeform_include_no_setup", label: "Explore NO_SETUP bars", path: "strategy.freeform_include_no_setup", desc: "Also call the freeform LLM on bars without detector candidates (higher spend)." },
    ],
  },
  {
    title: "Evidence gates",
    items: [
      { key: "bypass_evidence_gates", label: "Bypass E1/E2/G-LLM gates", path: "engine.bypass_evidence_gates", desc: "ADR 0002 opt-in override in any mode (incl. LIVE). Hard risk limits stay enforced.", badge: "re-auth", danger: true },
    ],
  },
];

export function Settings() {
  const config = useConfig();
  const toggles = useConfigToggles();
  const versions = useConfigVersions();
  const save = useSaveConfig();
  const saveToggle = useSaveConfigToggles();
  const [text, setText] = useState("");
  const [comment, setComment] = useState("");
  const [errors, setErrors] = useState<FieldError[]>([]);
  const [reauth, setReauth] = useState<(() => void) | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [toggleMsg, setToggleMsg] = useState<string | null>(null);
  const [toggleErr, setToggleErr] = useState<string | null>(null);

  useEffect(() => {
    if (config.data) setText(config.data.yaml);
  }, [config.data]);

  const submit = () => {
    setErrors([]);
    setSaved(null);
    save.mutate({ yaml: text, comment: comment || undefined }, {
      onSuccess: (r) => setSaved(r.changed ? `saved as version ${r.version_id}; the engine applies it at its next restart` : "unchanged"),
      onError: (e) => {
        if (e instanceof ApiError && e.needsReauth) setReauth(() => submit);
        else if (e instanceof ApiError && e.status === 422 && Array.isArray(e.body)) setErrors(e.body as FieldError[]);
        else setErrors([{ field: "(request)", message: e.message }]);
      },
    });
  };

  const flip = (key: ToggleKey, next: boolean) => {
    setToggleMsg(null);
    setToggleErr(null);
    const body: ConfigTogglesIn = { [key]: next };
    saveToggle.mutate(body, {
      onSuccess: (r) => setToggleMsg(r.changed ? `saved ${key}=${next} (version ${r.version_id}); applies on next restart` : "unchanged"),
      onError: (e) => {
        if (e instanceof ApiError && e.needsReauth) setReauth(() => () => flip(key, next));
        else setToggleErr(e.message);
      },
    });
  };

  if (config.isLoading) return <Loading />;
  const dirty = text !== config.data?.yaml;

  return (
    <div className="space-y-4">
      {toggles.data && (
        <Card title="Feature & protection toggles">
          <p className="mb-3 text-xs text-zinc-400">
            Changes save to <code>config/trading.yaml</code> and apply at the engine&apos;s next restart.
          </p>
          <div className="space-y-4">
            {TOGGLE_GROUPS.map((group) => (
              <div key={group.title}>
                <h3 className="label mb-1.5 text-[0.6875rem] text-amber-400/80">{group.title}</h3>
                <div className="divide-y divide-zinc-800 rounded border border-zinc-800">
                  {group.items.map((item) => {
                    const checked = toggles.data[item.key];
                    return (
                      <label
                        key={item.key}
                        className="flex cursor-pointer items-center justify-between gap-4 px-3 py-2 hover:bg-zinc-900/60"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-2 text-sm text-zinc-100">
                            <span className={item.danger ? "text-amber-300" : undefined}>{item.label}</span>
                            {item.badge && (
                              <span className="rounded border border-zinc-700 bg-zinc-900 px-1.5 py-0.5 text-[0.625rem] uppercase tracking-wide text-zinc-400">
                                {item.badge}
                              </span>
                            )}
                          </div>
                          <p className="text-xs text-zinc-400">
                            {item.desc} <code className="text-zinc-500">{item.path}</code>
                          </p>
                        </div>
                        <input
                          type="checkbox"
                          role="switch"
                          aria-label={item.label}
                          aria-checked={checked}
                          checked={checked}
                          disabled={saveToggle.isPending}
                          onChange={(e) => flip(item.key, e.target.checked)}
                          className="h-4 w-4 shrink-0 accent-emerald-500"
                        />
                      </label>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
          {toggleErr && <p role="alert" className="mt-2 text-sm text-rose-300">{toggleErr}</p>}
          {toggleMsg && <p role="status" className="mt-2 text-sm text-emerald-300">{toggleMsg}</p>}
        </Card>
      )}
      <div className="grid gap-4 lg:grid-cols-[1fr_22rem]">
        <Card title="Trading config (config/trading.yaml)">
          <textarea aria-label="config" spellCheck={false} className="h-[32rem] w-full rounded bg-zinc-950 p-2 font-mono text-xs" value={text} onChange={(e) => setText(e.target.value)} />
          <div className="mt-2 flex items-center gap-2">
            <input aria-label="comment" placeholder="comment (optional)" className="flex-1 rounded bg-zinc-800 px-2 py-1 text-sm" value={comment} onChange={(e) => setComment(e.target.value)} />
            <Button onClick={submit} disabled={!dirty || save.isPending}>Validate & save</Button>
          </div>
          {errors.length > 0 && (
            <ul className="mt-2 space-y-1 text-sm text-rose-300" role="alert">{errors.map((e, i) => <li key={i}><code>{e.field}</code>: {e.message}</li>)}</ul>
          )}
          {saved && <p className="mt-2 text-sm text-emerald-300" role="status">{saved}</p>}
        </Card>
        <Card title="History">
          <Table head={["When", "By", "Comment"]}>
            {(versions.data ?? []).map((v) => <tr key={v.id}><Td>{utc(v.created_at)}</Td><Td>{v.created_by}</Td><Td>{v.comment ?? ""}</Td></tr>)}
          </Table>
        </Card>
      </div>
      {reauth && <ReauthDialog onClose={() => setReauth(null)} onDone={() => { const retry = reauth; setReauth(null); retry(); }} />}
    </div>
  );
}
