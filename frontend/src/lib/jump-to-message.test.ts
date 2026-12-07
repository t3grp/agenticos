import { describe, expect, it, vi } from "vitest";

import { jumpToMessage } from "@/lib/jump-to-message";

function messageElement(id: string) {
  const target = document.createElement("div");
  target.setAttribute("data-message-id", id);
  target.scrollIntoView = vi.fn();
  target.animate = vi.fn();
  document.body.appendChild(target);
  return target;
}

function reducedMotion(matches: boolean) {
  vi.spyOn(window, "matchMedia").mockImplementation((query: string) => ({
    matches: matches && query === "(prefers-reduced-motion: reduce)",
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
}

describe("jumpToMessage", () => {
  it("says no when the message is not on the page", () => {
    expect(jumpToMessage("missing")).toBe(false);
  });

  it("scrolls to the message and lights it when motion is allowed", () => {
    const target = messageElement("m-1");
    reducedMotion(false);
    expect(jumpToMessage("m-1")).toBe(true);
    expect(target.scrollIntoView).toHaveBeenCalledWith({ behavior: "smooth", block: "center" });
    expect(target.animate).toHaveBeenCalledWith(
      [
        { backgroundColor: "var(--reply-flash, rgb(127 127 127 / 0.14))" },
        { backgroundColor: "transparent" },
      ],
      { duration: 1400, easing: "ease-out" },
    );
    target.remove();
  });

  it("scrolls without the flash when reduced motion is on", () => {
    const target = messageElement("m-2");
    reducedMotion(true);
    expect(jumpToMessage("m-2")).toBe(true);
    expect(target.scrollIntoView).toHaveBeenCalledWith({ behavior: "auto", block: "center" });
    expect(target.animate).not.toHaveBeenCalled();
    target.remove();
  });
});
