import type { Family } from "../model.generated";
import type { Action } from "./host";
import { letters, thing, verb, who } from "./words";

interface SentenceProps {
  action: Action;
  family: Family | undefined;
  /** How many letters to name. */
  most: number;
}

/** One action in plain words: who, what, and to which letters. */
export function Sentence({ action, family, most }: SentenceProps) {
  const names = letters(action, family, most);
  return (
    <>
      <strong>{who(action)}</strong>
      <span>
        {` ${verb(action)} `}
        {names ? <strong>{names}</strong> : thing(action)}
      </span>
    </>
  );
}
