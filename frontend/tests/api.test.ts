import { afterEach, describe, expect, it, vi } from "vitest";
import { compareImages, registerParticipant, submitImage, moderateSubmission } from "../lib/api";

afterEach(() => vi.unstubAllGlobals());
describe("typed backend API client", () => {
  it("preserves the original compare endpoint, field names, and multipart contract", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ score:88, classification:"Strong", metrics:{}, difference_image:"data:image/png;base64,AA==" }),{status:200})); vi.stubGlobal("fetch",fetchMock);
    const first = new File(["a"],"first.png",{type:"image/png"}); const second = new File(["b"],"second.png",{type:"image/png"});
    expect(await compareImages(first,second)).toMatchObject({score:88}); const [url,init] = fetchMock.mock.calls[0]; expect(url).toContain("/api/v1/compare"); expect(init.method).toBe("POST"); expect(init.body.get("first")).toBe(first); expect(init.body.get("second")).toBe(second);
  });
  it("keeps participant codes out of URLs and sends them only in headers", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({submission_id:"s1",score:80,classification:"Good",metrics:{},status:"pending"}),{status:201})); vi.stubGlobal("fetch",fetchMock);
    const file = new File(["image"],"candidate.png",{type:"image/png"}); await submitImage("event/1",file,"secret-code","once-key"); const [url,init] = fetchMock.mock.calls[0]; expect(url).not.toContain("secret-code"); expect(init.headers["X-Participant-Code"]).toBe("secret-code"); expect(init.headers["Idempotency-Key"]).toBe("once-key");
  });
  it("sends exact registration and moderation API payloads", async () => {
    const fetchMock = vi.fn().mockImplementation(() => new Response(JSON.stringify({}),{status:201})); vi.stubGlobal("fetch",fetchMock); await registerParticipant("e1","Ada"); expect(fetchMock.mock.calls[0][1].body).toBe(JSON.stringify({display_name:"Ada"}));
    await moderateSubmission("e1","s1","admin-token","verified"); expect(fetchMock.mock.calls[1][0]).toContain("/api/v1/admin/events/e1/submissions/s1"); expect(fetchMock.mock.calls[1][1].headers.Authorization).toBe("Bearer admin-token"); expect(fetchMock.mock.calls[1][1].body).toBe(JSON.stringify({status:"verified"}));
  });
  it("normalizes closed event, attempt limit, and network errors", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({detail:"Attempt limit reached."}),{status:409})); vi.stubGlobal("fetch",fetchMock); await expect(registerParticipant("e1","Ada")).rejects.toMatchObject({status:409,message:"Attempt limit reached."});
    vi.stubGlobal("fetch",vi.fn().mockRejectedValue(new Error("offline"))); await expect(registerParticipant("e1","Ada")).rejects.toThrow("Check your connection");
  });
});
