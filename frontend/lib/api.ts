export type CompareResult = { score: number; classification: string; metrics: Record<string, number>; difference_image: string };
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
export async function compareImages(first: File, second: File): Promise<CompareResult> {
  const form = new FormData(); form.append("first", first); form.append("second", second);
  const response = await fetch(`${API_URL}/api/v1/compare`, { method: "POST", body: form });
  const body = await response.json(); if (!response.ok) throw new Error(body.detail ?? "Comparison failed"); return body;
}
