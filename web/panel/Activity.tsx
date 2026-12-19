import type { Family } from "../model.generated";
import type { Action } from "./host";
import { Sentence } from "./Sentence";
import { age, reasonOf } from "./words";

const MOST_LETTERS = 8;

interface ActivityProps {
  actions: Action[];
  family: Family | undefined;
  /** The time that ages count from, in seconds. */
  asOf: number;
}

/** Everything agents did, with looks, checks, trials and failures. */
export function Activity({ actions, family, asOf }: ActivityProps) {
  return (
    <section className="live-activity" aria-label="Activity">
      <h3>Activity</h3>
      {actions.length === 0 ? (
        <p>Every look, check and change shows up here.</p>
      ) : (
        <ul>
          {actions.map((action) => (
            <li key={action.id} data-status={action.status}>
              <div className="live-deed">
                <span>
                  <Sentence
                    action={action}
                    family={family}
                    most={MOST_LETTERS}
                  />
                </span>
                <time>
                  {action.status === "running"
                    ? "Working"
                    : age(asOf - (action.ended ?? action.started))}
                </time>
              </div>
              {action.status === "done" && action.dry_run && (
                <div>Tried, not saved</div>
              )}
              {action.label && <div className="live-label">{action.label}</div>}
              {action.status === "failed" && (
                <div className="live-reason" title={action.note ?? undefined}>
                  {reasonOf(action, family)}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
