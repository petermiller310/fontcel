import type { ReactNode } from "react";
import type { Live } from "./feed";
import type { Action } from "./host";
import { Sentence } from "./Sentence";
import { age, reasonOf, who } from "./words";

const MOST_LETTERS = 4;
/** How long a finished action and a failure stay in the headline, in seconds. */
const JUST_DONE = 4;
const JUST_FAILED = 20;

interface StatusProps {
  live: Live;
  /** What happened in the project on screen, newest first. */
  actions: Action[];
  now: number;
  /** The time that ages count from, in seconds. */
  asOf: number;
}

interface Words {
  headline: ReactNode;
  detail?: ReactNode;
  /** Changes with the time alone, so it is not read out. */
  aging?: boolean;
}

function alsoWorking(action: Action, running: Action[]): string | null {
  const others = new Set(running.map(who));
  others.delete(who(action));
  if (others.size === 0) return action.label;
  const [one] = others;
  return others.size === 1
    ? `${one} is working too`
    : `${others.size} more agents are working too`;
}

function wordsFor({ live, actions, now, asOf }: StatusProps): Words {
  const { snapshot, trouble, ready, focus } = live;
  const family = snapshot?.family;
  const sentence = (action: Action) => (
    <Sentence action={action} family={family} most={MOST_LETTERS} />
  );

  if (trouble)
    return {
      headline: <strong>Reconnecting</strong>,
      detail: snapshot && "This is the last drawing received.",
    };
  if (!ready) return { headline: <strong>Connecting to Fontcel</strong> };

  const running = actions.filter((a) => a.status === "running");
  if (running.length > 0)
    return {
      headline: sentence(running[0]),
      detail: alsoWorking(running[0], running),
    };

  const last = actions.at(0);
  const since = last ? now - (last.ended ?? last.started) : Infinity;
  if (last?.status === "failed" && since < JUST_FAILED)
    return { headline: sentence(last), detail: reasonOf(last, family) };
  if (last && since < JUST_DONE)
    return {
      headline: sentence(last),
      detail: last.dry_run ? "Tried, not saved" : last.label,
    };

  if (focus?.matched_by === "none")
    return {
      headline: <strong>Waiting for the first letter</strong>,
      detail: "Ask for one in the chat. It shows here once saved.",
    };
  const save = snapshot?.activity?.at(0);
  if (!save) return { headline: "No changes yet" };
  return {
    headline: `Last change ${age(asOf - save.at)}`,
    detail: `${save.author}: ${save.label}`,
    aging: true,
  };
}

/** What is happening now, in one sentence, with one line of detail. */
export function Status(props: StatusProps) {
  const { headline, detail, aging } = wordsFor(props);
  return (
    <div className="live-status" role="status" aria-label="Agent status">
      <div className="live-headline" aria-live={aging ? "off" : undefined}>
        {headline}
      </div>
      <div className="live-detail">{detail}</div>
    </div>
  );
}
