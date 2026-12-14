import test from "node:test";
import assert from "node:assert/strict";
import { authenticityScore } from "../app/lib/photo-score.mjs";

test("authenticity runs from 1 for strong AI evidence to 10 for weak evidence", () => {
  assert.deepEqual([1, 5.5, 10].map(authenticityScore), [10, 5.5, 1]);
});

test("real, generated and edited benchmark examples use the same scale for both views", () => {
  assert.deepEqual([1.5, 10, 7.1].map(authenticityScore), [9.5, 1, 3.9]);
  assert.deepEqual([1.8, 9.7, 9.3].map(authenticityScore), [9.2, 1.3, 1.7]);
});

test("missing patch scores and invalid readings stay unavailable", () => {
  for (const value of [undefined, null, "1", NaN, Infinity, 0, 11]) {
    assert.equal(authenticityScore(value), null);
  }
});
