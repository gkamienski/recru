// Pulls the red-flag part out of a matcher rationale. The matcher returns one free-text
// rationale that walks through all six dimensions, so the red-flag details are the
// sentence(s) that name red flags, plus any follow-up sentences up to the next dimension.

const RED_FLAG_RE = /red[\s_-]*flags?/i;
const OTHER_DIMENSION_RE =
  /skill[\s_-]*match|salary[\s_-]*fit|seniority[\s_-]*fit|work[\s_-]*mode|location|contract[\s_-]*type|overall/i;
const MAX_FOLLOW_UP_SENTENCES = 3;

function splitSentences(text: string): string[] {
  return text
    .split(/(?<=[.!?])\s+|\n+/)
    .map((sentence) => sentence.replace(/^[\s\-*•\d.)]+/, '').trim())
    .filter((sentence) => sentence.length > 0);
}

export function extractRedFlagDetails(rationale: string | null | undefined): string[] {
  if (!rationale) return [];
  const sentences = splitSentences(rationale);
  const picked: string[] = [];

  sentences.forEach((sentence, index) => {
    if (!RED_FLAG_RE.test(sentence) || picked.includes(sentence)) return;
    picked.push(sentence);
    for (let next = index + 1; next <= index + MAX_FOLLOW_UP_SENTENCES; next += 1) {
      const followUp = sentences[next];
      if (followUp == null || RED_FLAG_RE.test(followUp) || OTHER_DIMENSION_RE.test(followUp)) {
        break;
      }
      picked.push(followUp);
    }
  });

  return picked;
}

export type RedFlagSeverity = 'low' | 'medium' | 'high';

export function redFlagSeverity(percent: number): RedFlagSeverity {
  if (percent >= 67) return 'high';
  if (percent >= 34) return 'medium';
  return 'low';
}
