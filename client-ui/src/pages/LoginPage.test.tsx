// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import LoginPage from "./LoginPage";
import { loginWithSession } from "../lib/auth";

vi.mock("../components/ToastProvider", () => ({ useToast: () => ({ push: vi.fn() }) }));
vi.mock("../lib/auth", () => ({ loginWithSession: vi.fn() }));

afterEach(() => {
  cleanup();
  delete window.__AIST_ROUTES__;
  window.location.hash = "";
  vi.restoreAllMocks();
});

describe("invitation sign-in", () => {
  it("returns an invitee who signs in from an invitation to that invitation", async () => {
    window.__AIST_ROUTES__ = {
      google_login_url: "", accept_invitation_url: "/auth/invitation/",
    } as NonNullable<typeof window.__AIST_ROUTES__>;
    window.location.hash = "#email=member%40example.com&invitation=signed-token";
    vi.mocked(loginWithSession).mockResolvedValue({ allowed_actions: [] } as unknown as Awaited<ReturnType<typeof loginWithSession>>);
    const replace = vi.fn();
    vi.spyOn(window, "location", "get").mockReturnValue({ ...window.location, hash: window.location.hash, replace });
    const onSuccess = vi.fn();

    render(<LoginPage onSuccess={onSuccess} />);
    expect(screen.getByPlaceholderText("Email or username")).toHaveValue("member@example.com");
    fireEvent.change(screen.getByPlaceholderText("password"), { target: { value: "pw" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => expect(replace).toHaveBeenCalledWith("/auth/invitation/#signed-token"));
    expect(onSuccess).not.toHaveBeenCalled();
  });
});

describe("Google sign-in", () => {
  it("offers sign-in and access requests through the configured backend route", () => {
    window.__AIST_ROUTES__ = { google_login_url: "/auth/google/" } as NonNullable<typeof window.__AIST_ROUTES__>;
    render(<LoginPage onSuccess={vi.fn()} />);
    const google = screen.getByRole("link", { name: "Continue with Google" });
    expect(google).toHaveAttribute("href", "/auth/google/");
    expect(google.querySelector("img")).toHaveAttribute("src", "/static/aist/img/google-g.png");
    expect(google.querySelector("img")).toHaveAttribute("alt", "");
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });

  it("keeps local login available when Google is not configured", () => {
    window.__AIST_ROUTES__ = { google_login_url: "" } as NonNullable<typeof window.__AIST_ROUTES__>;
    render(<LoginPage onSuccess={vi.fn()} />);
    expect(screen.queryByRole("link", { name: /Google/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });
});
