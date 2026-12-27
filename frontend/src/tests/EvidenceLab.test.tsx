import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { EvidenceLab } from "../components/lab/EvidenceLab";
import { optimize, requirements, type Passage } from "../components/lab/optimizer";

function passage(id: string, content: string, tokens: number, host = id): Passage {
  return { slice_id: id, title: id, url: "https://" + host + ".example.org", content,
    tokens, kind: "section", date: "2026-01-05", warnings: [] };
}

const items = [
  passage("full", "Blue red green", 70),
  passage("first", "blue green", 24),
  passage("second", "red", 15),
];
const terms = requirements("BLUE\n blue \nred\nGreen");

describe("Evidence Intelligence Lab", () => {
  it("minimizes total tokens and prefers fewer slices on a tie", () => {
    expect(terms).toHaveLength(3);
    expect(optimize(items, terms, [], 100)).toMatchObject({ minimum: 39, indices: [1, 2] });
    const equal = [passage("same", "blue red green", 39), ...items];
    expect(optimize(equal, terms, [], 100).indices).toEqual([0]);
  });

  it("distinguishes tight budgets from unavailable or unmatched evidence", () => {
    const plan = optimize(items, [...terms, "purple"], [items[0].url, items[2].url], 10);
    expect(plan.status.map(s => s.state)).toEqual(["Over budget", "Source off", "Over budget", "No match"]);
    expect(plan.minimum).toBeUndefined();
    expect(optimize(items, terms, [], 25).matched).toBe(2);
    expect(optimize(items, terms, [], 0).matched).toBe(0);
  });

  it("excludes every slice at a failed URL and finds an alternative", () => {
    const sameSource = [items[0], ...items.slice(1).map(p => ({ ...p, url: items[1].url }))];
    expect(optimize(sameSource, terms, [items[1].url], 100).indices).toEqual([0]);
  });

  it("matches phrases without matching parts of words or larger numbers", () => {
    const p = passage("x", "Use up to 1,024 MB for redwood. Trial\nplan only.", 20);
    const plan = optimize([p], requirements("24 MB\nred\ntrial plan\n1,024 MB"), [], 20);
    expect(plan.status.map(s => s.state)).toEqual(["No match", "No match", "Matched", "Matched"]);
  });

  it("compares a selected table against the previous snapshot and retains its note and date", async () => {
    const user = userEvent.setup();
    const content = "| Plan | Size |\n| --- | --- |\n| Basic | 15 MB |\n\nTrial only.";
    render(<EvidenceLab items={[passage("capacity", content, 50)]} onRemove={() => {}} onSearch={() => {}} />);
    await user.type(screen.getByLabelText("Required phrases"), "15 MB");
    await user.click(screen.getByRole("button", { name: "Save snapshot" }));
    await user.click(screen.getByRole("switch"));
    expect(screen.getByText(/No longer matched/)).toHaveTextContent("15 mb");
    await user.click(screen.getByText(/Previous selection/));
    expect(screen.getByRole("columnheader", { name: "Size" })).toBeVisible();
    expect(screen.getByText("Trial only.")).toBeVisible();
    expect(screen.getByText(/2026-01-05/, { selector: "details[open] .lab-meta" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Clear snapshot" }));
    expect(screen.queryByText(/Previous selection/)).toBeNull();
  });
});
