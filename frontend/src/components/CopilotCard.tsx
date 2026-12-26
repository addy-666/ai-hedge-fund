import { useState, type FormEvent } from "react";
import { useCopilot } from "../api/queries";
import { Button, Card, Loading } from "./ui";

const QUICK_TOPICS = [
  { label: "Crisis brake", question: "exposure crisis brake" },
  { label: "E2 incubation", question: "E2 incubation progress" },
  { label: "Decay", question: "strategy decay health" },
  { label: "LLM spend", question: "LLM spend today" },
  { label: "Evidence gates", question: "evidence gate bypass status" },
];

export function CopilotCard() {
  const [draft, setDraft] = useState("");
  const [asked, setAsked] = useState<string | undefined>(undefined);
  const copilot = useCopilot(asked);

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    const trimmed = draft.trim();
    if (trimmed) setAsked(trimmed);
  };

  if (copilot.isLoading && !copilot.data) return <Loading />;
  const data = copilot.data;
  if (!data) return null;

  return (
    <Card title="Ops Co-Pilot (read-only)">
      {!data.enabled ? (
        <p className="text-sm text-zinc-400">
          Disabled in config (<code>protection.copilot_enabled: false</code>). Enable it in Settings to view
          redacted briefings and ask telemetry questions.
        </p>
      ) : (
        <div className="space-y-3">
          <p className="num text-xs text-zinc-300">{data.headline}</p>
          <pre
            aria-label="copilot briefing"
            className="max-h-56 overflow-auto whitespace-pre-wrap rounded-sm border border-zinc-800 bg-zinc-950/80 p-2 font-mono text-xs leading-5 text-zinc-300"
          >
            {data.markdown}
          </pre>
          <div className="flex flex-wrap gap-1.5">
            {QUICK_TOPICS.map((t) => (
              <button
                key={t.label}
                type="button"
                onClick={() => {
                  setDraft(t.question);
                  setAsked(t.question);
                }}
                className="rounded border border-zinc-700 bg-zinc-900 px-2 py-0.5 text-xs text-zinc-300 hover:border-zinc-500 hover:text-zinc-100"
              >
                {t.label}
              </button>
            ))}
          </div>
          <form onSubmit={onSubmit} className="flex items-center gap-2">
            <input
              aria-label="copilot question"
              placeholder="Ask about exposure, E2 incubation, decay, LLM spend, or evidence gates..."
              className="flex-1 rounded bg-zinc-800 px-2 py-1 text-sm"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
            />
            <Button type="submit" disabled={!draft.trim() || copilot.isFetching}>
              Ask
            </Button>
          </form>
          {data.answer && (
            <p role="status" className="rounded border border-zinc-800 bg-zinc-900/70 p-2 text-sm text-emerald-300">
              {data.answer}
            </p>
          )}
        </div>
      )}
    </Card>
  );
}
