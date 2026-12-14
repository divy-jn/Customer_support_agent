// Historical and current workers store generation evidence (high = synthetic).
// Invert only at the staff display boundary so old reports use the same scale.
export function authenticityScore(score) {
  if (!Number.isFinite(score) || score < 1 || score > 10) return null;
  return Number((11 - score).toFixed(1));
}
