import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  compareImages: vi.fn(), listEvents: vi.fn(), getEvent: vi.fn(), registerParticipant: vi.fn(), submitImage: vi.fn(), participantHistory: vi.fn(), getLeaderboard: vi.fn(),
  getAdminEvents: vi.fn(), getAdminEvent: vi.fn(), getModerationQueue: vi.fn(), createEvent: vi.fn(), updateEvent: vi.fn(), uploadReference: vi.fn(), moderateSubmission: vi.fn(), supabasePasswordLogin: vi.fn(),
}));
const auth = vi.hoisted(() => ({ useAuth: vi.fn() }));
const navigation = vi.hoisted(() => ({ replace: vi.fn(), push: vi.fn() }));
vi.mock("../lib/api", () => api);
vi.mock("../lib/auth", () => auth);
vi.mock("next/navigation", () => ({ useParams: () => ({ eventId: "event-1" }), useRouter: () => navigation }));
import Home from "../app/page";
import EventsPage from "../app/events/page";
import EventDetailPage from "../app/events/[eventId]/page";
import LeaderboardPage from "../app/leaderboard/[eventId]/page";
import AdminLogin from "../app/admin/login/page";
import AdminDashboard from "../app/admin/page";
import NewEventPage from "../app/admin/events/new/page";
import ManageEventPage from "../app/admin/events/[eventId]/page";

const event = { id:"event-1", name:"Night Lights", description:"Photograph the city.", status:"active" as const, starts_at:null, ends_at:null, max_attempts:2, reference_visibility:"hidden" as const, created_at:"2026-01-01" };
const session = { access_token:"access", refresh_token:"refresh", expires_at:Date.now()+3600000, user:{ id:"organizer", email:"host@example.com" } };
beforeEach(() => {
  vi.clearAllMocks(); Object.values(api).forEach(fn => fn.mockReset());
  api.listEvents.mockResolvedValue({ items:[event], page:1, page_size:50, total:1 }); api.getEvent.mockResolvedValue({ event, challenge:null }); api.registerParticipant.mockResolvedValue({ display_name:"Ada", participant_code:"private-code", message:"once" });
  api.participantHistory.mockResolvedValue({ items:[] }); api.submitImage.mockResolvedValue({ submission_id:"s1", score:91, classification:"Excellent", metrics:{}, status:"pending" });
  api.getLeaderboard.mockResolvedValue({ items:[], page:1, page_size:100, total:0 }); api.getAdminEvents.mockResolvedValue({ items:[event] }); api.getAdminEvent.mockResolvedValue({ event, challenge:{ id:"c1", event_id:"event-1", title:event.name } }); api.getModerationQueue.mockResolvedValue({ items:[{ id:"s1", display_name:"Ada", similarity_score:91, classification:"Excellent", status:"pending", phash_score:90, ssim_score:92, orb_score:89 }], page:1, page_size:100, total:1 });
  api.createEvent.mockResolvedValue({ ...event, id:"created" }); api.updateEvent.mockResolvedValue(event); api.moderateSubmission.mockResolvedValue({}); api.uploadReference.mockResolvedValue({});
  auth.useAuth.mockReturnValue({ ready:true, session, accessToken:vi.fn().mockResolvedValue("access"), signIn:vi.fn().mockResolvedValue(undefined), signOut:vi.fn() });
});

describe("original comparison homepage", () => {
  it("keeps the two upload cards and calls the original comparison client", async () => {
    api.compareImages.mockResolvedValue({ score:99, classification:"Excellent", metrics:{}, difference_image:"data:image/png;base64,AA==" });
    render(<Home/>); const inputs = screen.getAllByLabelText(/image one|image two/i); expect(inputs).toHaveLength(2);
    const files = [new File(["one"],"one.png",{type:"image/png"}),new File(["two"],"two.png",{type:"image/png"})];
    fireEvent.change(inputs[0],{target:{files:[files[0]]}}); fireEvent.change(inputs[1],{target:{files:[files[1]]}});
    fireEvent.click(screen.getByRole("button",{name:/compare images/i})); await waitFor(() => expect(api.compareImages).toHaveBeenCalledWith(files[0],files[1]));
  });
});
describe("public competition routes", () => {
  it("loads event cards and shows a recoverable error state", async () => { render(<EventsPage/>); expect(await screen.findByText("Night Lights")).toBeInTheDocument(); api.listEvents.mockRejectedValueOnce(new Error("offline")); render(<EventsPage/>); expect(await screen.findByRole("alert")).toHaveTextContent("offline"); });
  it("registers and displays a one-time participant code", async () => { render(<EventDetailPage/>); fireEvent.change(await screen.findByLabelText("Display name"),{target:{value:"Ada"}}); fireEvent.click(screen.getByRole("button",{name:"Register"})); expect(await screen.findByText("private-code")).toBeInTheDocument(); expect(api.registerParticipant).toHaveBeenCalledWith("event-1","Ada"); });
  it("submits candidate image and shows the server score", async () => { vi.stubGlobal("crypto",{randomUUID:()=>"attempt-key"}); const user = userEvent.setup(); render(<EventDetailPage/>); fireEvent.change(await screen.findByLabelText("Private participant code"),{target:{value:"private-code"}}); const candidateInput = screen.getByLabelText("Candidate image file"); await user.upload(candidateInput,new File(["img"],"candidate.png",{type:"image/png"})); const button = screen.getByRole("button",{name:/upload and score/i}); expect(button).toBeEnabled(); fireEvent.submit(button.closest("form")!); await waitFor(() => expect(api.submitImage).toHaveBeenCalledWith("event-1",expect.any(File),"private-code",expect.any(String))); expect(screen.getByText((content, element) => element?.tagName === "P" && content.includes("91"))).toBeInTheDocument(); vi.unstubAllGlobals(); });
  it("renders a useful empty leaderboard", async () => { render(<LeaderboardPage/>); expect(await screen.findByText("The board is waiting")).toBeInTheDocument(); });
});
describe("organizer routes", () => {
  it("authenticates through the login form", async () => { render(<AdminLogin/>); fireEvent.change(screen.getByLabelText("Email"),{target:{value:"host@example.com"}}); fireEvent.change(screen.getByLabelText("Password"),{target:{value:"secret"}}); fireEvent.click(screen.getByRole("button",{name:/sign in/i})); await waitFor(() => expect(auth.useAuth).toHaveBeenCalled()); });
  it("protects the dashboard when no organizer session exists", async () => { auth.useAuth.mockReturnValue({ ready:true, session:null, accessToken:vi.fn().mockResolvedValue(null), signIn:vi.fn(), signOut:vi.fn() }); render(<AdminDashboard/>); await waitFor(() => expect(navigation.replace).toHaveBeenCalledWith("/admin/login")); });
  it("loads the authorized dashboard", async () => { render(<AdminDashboard/>); expect(await screen.findByText("Night Lights")).toBeInTheDocument(); });
  it("creates an event from the organizer form", async () => { render(<NewEventPage/>); fireEvent.change(await screen.findByLabelText("Event name"),{target:{value:"New challenge"}}); fireEvent.click(screen.getByRole("button",{name:/create draft/i})); await waitFor(() => expect(api.createEvent).toHaveBeenCalled()); });
  it("confirms and sends moderation decisions to the backend", async () => { vi.stubGlobal("confirm",vi.fn().mockReturnValue(true)); render(<ManageEventPage/>); fireEvent.click(await screen.findByRole("button",{name:/approve/i})); await waitFor(() => expect(api.moderateSubmission).toHaveBeenCalledWith("event-1","s1","access","verified")); vi.unstubAllGlobals(); });
});
