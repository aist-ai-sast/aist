// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import LoginPage from "./LoginPage";

vi.mock("../components/ToastProvider", () => ({ useToast: () => ({ push: vi.fn() }) }));
vi.mock("../lib/auth", () => ({ loginWithSession: vi.fn() }));

afterEach(() => {
  cleanup();
  delete window.__AIST_ROUTES__;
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
