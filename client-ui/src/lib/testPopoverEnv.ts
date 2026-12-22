import { fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, vi } from "vitest";

async function openSelect(select: HTMLElement) {
  await waitFor(() => expect(select).toBeEnabled());
  fireEvent.click(select);
}

/** Opens the SelectField ``select`` once it is enabled and picks the option named ``option``. */
export async function chooseSelectOption(select: HTMLElement, option: string) {
  await openSelect(select);
  fireEvent.click(await screen.findByRole("option", { name: option }));
}

/** Opens the SelectField ``select`` once it is enabled and returns the names of the options it offers. */
export async function listSelectOptions(select: HTMLElement): Promise<string[]> {
  await openSelect(select);
  return (await screen.findAllByRole("option")).map((option) => option.textContent?.trim() ?? "");
}

/**
 * jsdom lacks the layout APIs that Radix Popover and cmdk use to position a dropdown and
 * to keep the highlighted row in view. Any test that opens a searchable SelectField, a
 * TagFilter or another cmdk list installs these first; without them the component throws
 * on open rather than failing the assertion you meant to make.
 */
export function installPopoverTestEnv() {
  Element.prototype.scrollIntoView = vi.fn();
  if (!("ResizeObserver" in globalThis)) {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
  }
  if (!Element.prototype.hasPointerCapture) {
    Element.prototype.hasPointerCapture = () => false;
  }
  if (!Element.prototype.releasePointerCapture) {
    Element.prototype.releasePointerCapture = () => {};
  }
  if (!Element.prototype.setPointerCapture) {
    Element.prototype.setPointerCapture = () => {};
  }
}

/** jsdom lacks `matchMedia`, which antd reads on mount to pick its responsive layout. */
export function installMatchMediaStub() {
  window.matchMedia = vi.fn().mockImplementation(() => ({
    matches: false,
    addListener: vi.fn(),
    removeListener: vi.fn(),
  }));
}
