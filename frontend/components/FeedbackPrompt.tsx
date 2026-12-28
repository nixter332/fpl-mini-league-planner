"use client";

import { useEffect, useState } from "react";
import { sendFeedback, type FeedbackContext } from "@/lib/api";
import { track } from "@/lib/analytics";
import { visitCount } from "@/lib/install";

const ASKED = "feedback-prompt:v1";
const ANSWERS = ["Yes, every week", "Sometimes", "Probably not"] as const;

function remember() {
  try {
    localStorage.setItem(ASKED, "1");
  } catch {
    /* ignore */
  }
}

/** One question, asked once, from a visitor's second visit on: would they use this every
 * deadline, and what's missing? Feedback was rare (2 in 3 weeks), so we ask at a good moment
 * (plans just loaded) instead of waiting for people to find "Send feedback". Anonymous, as all feedback. */
export function FeedbackPrompt({ context }: { context: FeedbackContext }) {
  const [show, setShow] = useState(false);
  const [answer, setAnswer] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [done, setDone] = useState(false);

  useEffect(() => {
    try {
      if (localStorage.getItem(ASKED) || visitCount() < 2) return;
    } catch {
      return; // storage blocked: we couldn't remember the answer, so don't ask
    }
    // Asked once: it's remembered as soon as it's shown, not only when answered. It used to
    // reappear on every visit until answered (48 showings to 6 people, no answers, Dec 2026).
    remember();
    setShow(true);
    track("feedback_prompt_shown");
  }, []);

  if (!show) return null;
  if (done) {
    return <div className="rounded-2xl border border-line bg-surface p-3.5 text-[13px] text-text2">Thanks, that really helps.</div>;
  }
  const send = (note: string) => {
    remember();
    setDone(true);
    track("feedback_prompt_answered", { answer, note: note.trim().length > 0 });
    sendFeedback({ kind: "general", useful: null, text: `Use it every deadline? ${answer}.${note.trim() ? ` ${note.trim()}` : ""}`, context }).catch(() => {});
  };

  return (
    <div className="flex flex-col gap-2.5 rounded-2xl border-[1.5px] border-accent-line bg-surface p-3.5" data-testid="feedback-prompt">
      <div className="flex items-start justify-between gap-3">
        <div className="text-[13px] font-semibold">Quick question: would you use this before every deadline?</div>
        <button
          type="button"
          aria-label="Not now"
          onClick={() => {
            remember();
            setShow(false);
            track("feedback_prompt_dismissed");
          }}
          className="shrink-0 text-xs text-text3 underline"
        >
          Not now
        </button>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {ANSWERS.map((a) => (
          <button
            key={a}
            type="button"
            aria-pressed={answer === a}
            onClick={() => setAnswer(a)}
            className={`rounded-full px-3 py-1.5 text-xs font-semibold ${answer === a ? "bg-accent text-white" : "bg-pill text-text2"}`}
          >
            {a}
          </button>
        ))}
      </div>
      {answer && (
        <div className="flex flex-col gap-2">
          <textarea
            value={text}
            maxLength={800}
            rows={2}
            onChange={(e) => setText(e.target.value)}
            placeholder={answer === ANSWERS[0] ? "What would make it even better? (optional)" : "What's missing or getting in the way? (optional)"}
            aria-label="What would help"
            className="resize-none rounded-lg border border-input-line bg-input px-2 py-1.5 text-[13px] text-text placeholder:text-text3"
          />
          <button type="button" onClick={() => send(text)} className="self-end rounded-lg bg-accent px-3 py-1.5 text-xs font-semibold text-white">
            Send
          </button>
        </div>
      )}
    </div>
  );
}
