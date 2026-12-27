import type { OpenResponse } from "../../types/api";

export type Passage = OpenResponse & { url: string; title: string; tokens: number };
export const MAX_REQUIREMENTS = 10;
export const MAX_PASSAGES = 24;

function normalize(text: string) {
  return text.trim().replace(/\s+/g, " ").toLowerCase();
}

// Match whole phrases, avoiding partial words or digits inside larger numbers.
function includesPhrase(text: string, phrase: string) {
  const literal = phrase.replace(/[.*+?^$()|[\]\\]/g, "\\$&");
  const start = /^\d/.test(phrase) ? "(?<!\\d[.,])" : "";
  const end = /\d$/.test(phrase) ? "(?![.,]\\d)" : "";
  return new RegExp("(?<![\\p{L}\\p{N}])" + start + literal + end + "(?![\\p{L}\\p{N}])", "u").test(text);
}

export function requirements(input: string) {
  return [...new Set(input.split("\n").map(normalize).filter(Boolean))];
}

interface Plan { mask: number; cost: number; indices: number[] }

function cheaper(a: Plan, b: Plan) {
  return a.cost < b.cost || (a.cost === b.cost && a.indices.length < b.indices.length);
}

function count(mask: number) {
  let n = 0;
  for (; mask; mask &= mask - 1) n++;
  return n;
}

// One bit per requirement. Keep only the cheapest collection for each exact
// coverage mask. A snapshot of the previous states prevents reuse of a passage.
export function optimize(items: Passage[], terms: string[], disabled: string[], limit: number) {
  if (terms.length > MAX_REQUIREMENTS) throw new RangeError("Too many requirements");
  const masks = items.map(item => {
    const text = normalize(item.content);
    return terms.reduce((mask, term, i) => includesPhrase(text, term) ? mask | (1 << i) : mask, 0);
  });
  const empty: Plan = { mask: 0, cost: 0, indices: [] };
  const plans = new Map([[0, empty]]);
  let available = 0;
  items.forEach((item, index) => {
    if (!masks[index] || disabled.includes(item.url)) return;
    available |= masks[index];
    for (const plan of Array.from(plans.values())) {
      const mask = plan.mask | masks[index];
      if (mask === plan.mask) continue;
      const next = { mask, cost: plan.cost + item.tokens, indices: [...plan.indices, index] };
      const prev = plans.get(mask);
      if (!prev || cheaper(next, prev)) plans.set(mask, next);
    }
  });

  let best = empty;
  for (const plan of plans.values()) {
    if (plan.cost > limit) continue;
    const gain = count(plan.mask) - count(best.mask);
    if (gain > 0 || (!gain && cheaper(plan, best))) best = plan;
  }
  const status = terms.map((term, i) => {
    const bit = 1 << i;
    const via = best.indices.filter(j => masks[j] & bit);
    const state = via.length ? "Matched" : available & bit ? "Over budget"
      : masks.some(mask => mask & bit) ? "Source off" : "No match";
    return { term, state, via };
  });
  return { ...best, status, matched: count(best.mask), minimum: plans.get((1 << terms.length) - 1)?.cost };
}
