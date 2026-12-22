import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DEFAULT_APPEARANCE, type UserAppearance } from "@/lib/user-appearance";
import { useThemeStore } from "@/stores/theme-store";
import { AppearanceSettings } from "./appearance-settings";

const env = vi.hoisted(() => ({
  owner: "alice",
  preferences: undefined as UserAppearance | undefined,
  error: null as Error | null,
  pending: false,
  save: vi.fn(),
  reset: vi.fn(),
  refetch: vi.fn(),
  reduced: false,
  mounted: true,
}));
vi.mock("@/hooks/use-user-appearance", () => ({ useUserAppearance: () => env }));
vi.mock("@/hooks/use-reduced-motion", () => ({ useReducedMotion: () => env.reduced }));
vi.mock("@/hooks/use-mounted", () => ({ useMounted: () => env.mounted }));

function group(name: string) {
  return screen.getByRole("radiogroup", { name });
}

beforeEach(() => {
  env.owner = "alice";
  env.preferences = { ...DEFAULT_APPEARANCE };
  env.error = null;
  env.pending = false;
  env.reduced = false;
  env.mounted = true;
  env.save.mockReset().mockResolvedValue({});
  env.reset.mockReset().mockResolvedValue({});
  useThemeStore.setState({ theme: "system", look: "standard", palette: "soft", chatFont: "sans" });
});

describe("AppearanceSettings", () => {
  it("previews choices without saving or dressing the console until Apply", async () => {
    const { container } = render(<AppearanceSettings />);
    expect(container.querySelector('[data-tour="settings-appearance"]')).toHaveTextContent(
      "Appearance",
    );
    await userEvent.click(within(group("Theme")).getByRole("radio", { name: "Dark" }));
    await userEvent.click(within(group("Accent colour")).getByRole("radio", { name: "Blue" }));
    expect(screen.getByRole("region", { name: "Live preview" })).toBeInTheDocument();
    expect(useThemeStore.getState().theme).toBe("system");
    expect(env.save).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(env.save).toHaveBeenCalledWith({ theme: "dark", accent: "blue" });
  });

  it("shows a separate palette picker with keyboard navigation and a reset", async () => {
    render(<AppearanceSettings />);
    expect(screen.queryByRole("button", { name: /Compare shades/i })).not.toBeInTheDocument();
    const picker = within(group("Shades"));
    const initial = picker.getByRole("radio", { name: "Soft" });
    expect(initial).toBeChecked();
    expect(picker.getAllByRole("radio")).toHaveLength(4);
    initial.focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(picker.getByRole("radio", { name: "Deep" })).toBeChecked();
    await userEvent.click(picker.getByRole("radio", { name: "Contrast" }));
    expect(useThemeStore.getState()).toMatchObject({
      theme: "system",
      look: "standard",
      palette: "contrast",
    });
    await userEvent.click(picker.getByRole("radio", { name: "Classic" }));
    expect(useThemeStore.getState().palette).toBe("classic");
    await userEvent.click(initial);
    expect(useThemeStore.getState().palette).toBe("soft");
  });

  it("lets a reader preview and pick a reply font with the keyboard", async () => {
    render(<AppearanceSettings />);
    const picker = within(group("Reply font"));
    const initial = picker.getByRole("radio", { name: "Inter" });
    expect(initial).toBeChecked();
    initial.focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(picker.getByRole("radio", { name: "Serif" })).toBeChecked();
    expect(useThemeStore.getState().chatFont).toBe("serif");
    await userEvent.click(picker.getByRole("radio", { name: "Mono" }));
    expect(useThemeStore.getState().chatFont).toBe("mono");
  });

  it("switches the theme the account menu also switches, on Apply", async () => {
    render(<AppearanceSettings />);
    expect(within(group("Theme")).getByRole("radio", { name: "System" })).toBeChecked();

    await userEvent.click(within(group("Theme")).getByRole("radio", { name: "Dark" }));

    expect(within(group("Theme")).getByRole("radio", { name: "Dark" })).toBeChecked();
    expect(useThemeStore.getState().theme).toBe("system");
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(env.save).toHaveBeenCalledWith({ theme: "dark" });
  });

  it("keeps the voice glow style the person picks, and says what it is", async () => {
    render(<AppearanceSettings />);
    await userEvent.click(screen.getByText("Interface details"));
    expect(screen.queryByText("How the chat box reacts to your voice while dictating")).toBeNull();
    await userEvent.click(
      within(group("Voice glow").parentElement!).getByRole("button", { name: "More information" }),
    );
    expect(screen.getByText("How the chat box reacts to your voice while dictating")).toBeVisible();
    await userEvent.keyboard("{Escape}");

    await userEvent.click(within(group("Voice glow")).getByRole("radio", { name: "Vivid" }));

    expect(within(group("Voice glow")).getByRole("radio", { name: "Vivid" })).toBeChecked();
    expect(env.save).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(env.save).toHaveBeenCalledWith({ voice_glow: "vivid" });
  });

  it("keeps motion with the interface details and sets it there", async () => {
    render(<AppearanceSettings />);
    await userEvent.click(screen.getByText("Interface details"));
    expect(within(group("Motion")).getByRole("radio", { name: "System" })).toBeChecked();

    await userEvent.click(within(group("Motion")).getByRole("radio", { name: "Reduce" }));

    expect(env.save).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(env.save).toHaveBeenCalledWith({ motion: "reduce" });
  });

  it("chooses how workflow steps are drawn, and says what each does", async () => {
    render(<AppearanceSettings />);
    await userEvent.click(screen.getByText("Interface details"));
    expect(within(group("Workflow steps")).getByRole("radio", { name: "In colour" })).toBeChecked();
    expect(screen.queryByText(/Simple keeps the tiles neutral/)).toBeNull();
    await userEvent.click(
      within(group("Workflow steps").parentElement!).getByRole("button", {
        name: "More information",
      }),
    );
    expect(screen.getByText(/Simple keeps the tiles neutral/)).toBeVisible();
    await userEvent.keyboard("{Escape}");

    await userEvent.click(within(group("Workflow steps")).getByRole("radio", { name: "Simple" }));

    expect(within(group("Workflow steps")).getByRole("radio", { name: "Simple" })).toBeChecked();
    expect(env.save).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(env.save).toHaveBeenCalledWith({ workflow_nodes: "simple" });
  });

  it("offers no glow under reduced motion, says why, and keeps the stored style", async () => {
    env.reduced = true;
    env.preferences = { ...DEFAULT_APPEARANCE, voice_glow: "vivid" };
    render(<AppearanceSettings />);
    await userEvent.click(screen.getByText("Interface details"));

    const glow = group("Voice glow");
    expect(within(glow).getByRole("radio", { name: "Off" })).toBeChecked();
    for (const radio of within(glow).getAllByRole("radio")) expect(radio).toBeDisabled();
    expect(screen.getByText("Off while reduced motion is on")).toBeInTheDocument();
    // Nothing was changed, so there is nothing to apply: the stored vivid
    // style is left exactly as it was rather than saved back as off.
    expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
    expect(env.save).not.toHaveBeenCalled();
    // Motion itself stays reachable - it is how reduced motion is turned off.
    expect(within(group("Motion")).getByRole("radio", { name: "Full" })).toBeEnabled();
  });

  it("discards a preview without writing account preferences", async () => {
    render(<AppearanceSettings />);
    await userEvent.click(within(group("Style")).getByRole("radio", { name: /Midnight/ }));
    await userEvent.click(screen.getByRole("button", { name: "Discard preview" }));
    expect(within(group("Style")).getByRole("radio", { name: /Standard/ })).toBeChecked();
    expect(env.save).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
  });

  it("keeps an unsuccessful save available to retry", async () => {
    env.save.mockRejectedValue(new Error("offline"));
    render(<AppearanceSettings />);
    await userEvent.click(within(group("Text size")).getByRole("radio", { name: "Large" }));
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(within(group("Text size")).getByRole("radio", { name: "Large" })).toBeChecked();
    expect(screen.getByRole("button", { name: "Apply" })).toBeEnabled();
  });

  it("resets the account explicitly and clears a pending preview", async () => {
    render(<AppearanceSettings />);
    await userEvent.click(within(group("Theme")).getByRole("radio", { name: "Dark" }));
    await userEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));
    expect(env.reset).toHaveBeenCalledOnce();
    expect(within(group("Theme")).getByRole("radio", { name: "System" })).toBeChecked();
  });

  it("keeps a preview after a refused reset and lets the person retry", async () => {
    env.reset.mockRejectedValueOnce(new Error("reset unavailable"));
    render(<AppearanceSettings />);
    await userEvent.click(within(group("Theme")).getByRole("radio", { name: "Dark" }));
    await userEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));
    expect(within(group("Theme")).getByRole("radio", { name: "Dark" })).toBeChecked();
    expect(screen.getByRole("button", { name: "Apply" })).toBeEnabled();
    expect(useThemeStore.getState().theme).toBe("system");

    await userEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));
    expect(env.reset).toHaveBeenCalledTimes(2);
    expect(within(group("Theme")).getByRole("radio", { name: "System" })).toBeChecked();
    expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
  });

  it("keeps corner changes in the preview until they are applied", async () => {
    render(<AppearanceSettings />);
    await userEvent.click(within(group("Corners")).getByRole("radio", { name: "Rounded" }));
    expect(within(group("Corners")).getByRole("radio", { name: "Rounded" })).toBeChecked();
    expect(env.save).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(env.save).toHaveBeenCalledWith({ radius: "rounded" });
  });

  it("does not let one person's unsaved preview follow another account", async () => {
    const view = render(<AppearanceSettings />);
    await userEvent.click(within(group("Theme")).getByRole("radio", { name: "Dark" }));
    env.owner = "bob";
    env.preferences = { ...DEFAULT_APPEARANCE, look: "paper" };
    view.rerender(<AppearanceSettings />);
    expect(within(group("Theme")).getByRole("radio", { name: "System" })).toBeChecked();
    expect(within(group("Style")).getByRole("radio", { name: /Paper/ })).toBeChecked();
    expect(env.save).not.toHaveBeenCalled();
  });

  it("does not expose editable defaults while saved preferences are unavailable", async () => {
    env.preferences = undefined;
    env.error = new Error("offline");
    render(<AppearanceSettings />);
    expect(screen.getByRole("alert")).toHaveTextContent("could not be loaded");
    expect(screen.queryByRole("radiogroup")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(env.refetch).toHaveBeenCalledOnce();
  });

  it("saves motion, glow and workflow choices with the same account", async () => {
    render(<AppearanceSettings />);
    await userEvent.click(screen.getByText("Interface details"));
    await userEvent.click(within(group("Motion")).getByRole("radio", { name: "Reduce" }));
    await userEvent.click(within(group("Voice glow")).getByRole("radio", { name: "Vivid" }));
    await userEvent.click(within(group("Workflow steps")).getByRole("radio", { name: "Simple" }));
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(env.save).toHaveBeenCalledWith({
      motion: "reduce",
      voice_glow: "vivid",
      workflow_nodes: "simple",
    });
  });

  it("keeps theme and style visible while motion and the other interface details stay collapsed", async () => {
    render(<AppearanceSettings />);
    expect(group("Theme")).toBeVisible();
    expect(group("Style")).toBeVisible();
    expect(group("Motion")).not.toBeVisible();
    expect(group("Voice glow")).not.toBeVisible();
    expect(group("Workflow steps")).not.toBeVisible();
    await userEvent.click(screen.getByText("Interface details"));
    expect(group("Motion")).toBeVisible();
    expect(group("Voice glow")).toBeVisible();
    expect(group("Workflow steps")).toBeVisible();
  });
});
