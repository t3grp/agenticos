import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AccountPreferences, AppearanceMenu, LanguageMenu } from "./account-preferences";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useThemeStore } from "@/stores/theme-store";

const env = vi.hoisted(() => ({
  mounted: true,
  phone: false,
  localeChoice: false,
  push: vi.fn(),
  save: vi.fn(),
  choose: vi.fn(),
}));

vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));

vi.mock("@/hooks/use-user-appearance", () => ({
  useUserAppearance: () => ({ preferences: {}, pending: false, save: env.save }),
}));

vi.mock("./status-menu", () => ({
  StatusMenu: ({ expanded, toggle }: { expanded: boolean; toggle: () => void }) => (
    <button type="button" aria-expanded={expanded} onClick={toggle}>
      Status
    </button>
  ),
}));
vi.mock("@/hooks/use-phone-layout", () => ({ usePhoneLayout: () => env.phone }));
vi.mock("@/hooks/use-mounted", () => ({ useMounted: () => env.mounted }));
vi.mock("@/hooks/use-choose-locale", () => ({ useChooseLocale: () => env.choose }));
vi.mock("@/lib/locale-navigation", () => ({
  usePathname: () => "/agents",
  useRouter: () => ({ push: env.push }),
}));
// The fork ships English only (T3_FORK.md), so `hasLocaleChoice` is false and
// AccountPreferences renders no language section. One test stands a second
// locale in to exercise that section's wiring, as start-member.test.tsx does;
// production keeps `locales = ["en"]`.
vi.mock("@/lib/locales", () => ({
  locales: ["en"],
  defaultLocale: "en",
  retiredLocales: [],
  get hasLocaleChoice() {
    return env.localeChoice;
  },
}));

/** The account menu, open, holding one submenu. */
function inMenu(submenu: ReactNode) {
  return render(
    <DropdownMenu open>
      <DropdownMenuTrigger>account</DropdownMenuTrigger>
      <DropdownMenuContent>{submenu}</DropdownMenuContent>
    </DropdownMenu>,
  );
}

async function openSubmenu(name: RegExp) {
  await userEvent.click(screen.getByRole("menuitem", { name }));
}

beforeEach(() => {
  env.mounted = true;
  env.phone = false;
  env.localeChoice = false;
  env.push.mockClear();
  env.save.mockReset().mockResolvedValue({});
  env.choose.mockClear();
  vi.mocked(toast.error).mockClear();
  useThemeStore.setState({ theme: "system", look: "standard", palette: "soft", chatFont: "sans" });
});

describe("AppearanceMenu", () => {
  it.each([true, false])(
    "allows repeated palette and mode changes without closing Appearance (phone %s)",
    async (phone) => {
      env.phone = phone;
      inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
      await openSubmenu(/Appearance/);
      const option = (name: string) => screen.getByRole("menuitemradio", { name });
      expect(screen.queryByRole("menuitem", { name: /Compare shades/i })).not.toBeInTheDocument();
      expect(option("Soft")).toBeChecked();
      await userEvent.click(option("Classic"));
      expect(option("Classic")).toBeChecked();
      await userEvent.click(option("Deep"));
      await userEvent.click(option("Dark"));
      expect(option("Deep")).toBeChecked();
      await userEvent.click(option("Soft"));
      expect(option("Soft")).toBeChecked();
      expect(useThemeStore.getState()).toMatchObject({
        palette: "soft",
        look: "standard",
        theme: "dark",
      });
    },
  );

  it.each([false, true])("changes the reply font in the open menu (phone %s)", async (phone) => {
    env.phone = phone;
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
    await openSubmenu(/Appearance/);
    expect(screen.getByRole("menuitemradio", { name: "Inter" })).toBeChecked();
    await userEvent.click(screen.getByRole("menuitemradio", { name: "Serif" }));
    expect(screen.getByRole("menuitemradio", { name: "Serif" })).toBeChecked();
    expect(useThemeStore.getState().chatFont).toBe("serif");
    await userEvent.click(screen.getByRole("menuitemradio", { name: "Mono" }));
    expect(useThemeStore.getState().chatFont).toBe("mono");
  });

  it("keeps the phone theme choices inside the account menu", async () => {
    env.phone = true;
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
    await openSubmenu(/Appearance/);
    expect(screen.getAllByRole("menu")).toHaveLength(1);
    await userEvent.click(screen.getByRole("menuitemradio", { name: "Dark" }));
    expect(useThemeStore.getState().theme).toBe("dark");
  });

  it("shows the appearance panel inline on a phone, with no language panel", async () => {
    // English-only deployment: hasLocaleChoice is false, so AccountPreferences
    // offers no Language section at all (upstream's one-panel-at-a-time test
    // assumed a second panel to switch to).
    env.phone = true;
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
    expect(screen.queryByRole("menuitem", { name: /Language/ })).toBeNull();
    await openSubmenu(/Appearance/);
    expect(screen.getByRole("menuitemradio", { name: "Dark" })).toBeVisible();
  });

  it("collapses Status when a different phone preference opens", async () => {
    env.phone = true;
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
    const status = screen.getByRole("button", { name: "Status" });
    await userEvent.click(status);
    expect(status).toHaveAttribute("aria-expanded", "true");
    await userEvent.click(status);
    expect(status).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(status);
    await userEvent.click(screen.getByRole("menuitem", { name: /Appearance/ }));
    expect(status).toHaveAttribute("aria-expanded", "false");
  });

  it("shows only one preference panel at a time on a phone", async () => {
    env.phone = true;
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
    await openSubmenu(/Appearance/);
    expect(screen.getByRole("menuitemradio", { name: "Dark" })).toBeVisible();
  });

  it("expands and collapses its own panel on a phone when standalone", async () => {
    env.phone = true;
    inMenu(<AppearanceMenu />);
    const trigger = screen.getByRole("menuitem", { name: /Appearance/ });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("menuitemradio", { name: "Dark" })).toBeNull();
    await userEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("menuitemradio", { name: "Dark" })).toBeVisible();
    await userEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("menuitemradio", { name: "Dark" })).toBeNull();
  });

  it("keeps one phone panel open at a time when a language choice exists", async () => {
    env.phone = true;
    env.localeChoice = true;
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
    const language = screen.getByRole("menuitem", { name: /Language/ });
    const appearance = screen.getByRole("menuitem", { name: /Appearance/ });
    await userEvent.click(language);
    expect(language).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("menuitemradio", { name: /English/ })).toBeVisible();
    await userEvent.click(appearance);
    expect(language).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("menuitemradio", { name: /English/ })).toBeNull();
    expect(appearance).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("menuitemradio", { name: "Dark" })).toBeVisible();
    await userEvent.click(appearance);
    expect(appearance).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("menuitemradio", { name: "Dark" })).toBeNull();
  });

  it("switches the theme", async () => {
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
    expect(screen.getByRole("menuitem", { name: /Appearance/ })).toHaveTextContent("Standard");
    await openSubmenu(/Appearance/);

    await userEvent.click(await screen.findByRole("menuitemradio", { name: "Dark" }));

    expect(env.save).toHaveBeenCalledWith({ theme: "dark" });
  });

  it("reports a refused save and retains the acknowledged appearance", async () => {
    env.save.mockRejectedValueOnce(new Error("appearance unavailable"));
    useThemeStore.setState({ theme: "dark", look: "paper" });
    inMenu(<AppearanceMenu />);
    await openSubmenu(/Appearance/);
    await userEvent.click(screen.getByRole("menuitemradio", { name: "Glass" }));

    expect(env.save).toHaveBeenCalledWith({ look: "glass" });
    expect(toast.error).toHaveBeenCalledOnce();
    expect(useThemeStore.getState()).toMatchObject({ theme: "dark", look: "paper" });
  });

  it("names no theme before mount", () => {
    env.mounted = false;
    useThemeStore.setState({ theme: "dark" });
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);

    expect(screen.getByRole("menuitem", { name: /Appearance/ })).not.toHaveTextContent("Dark");
  });

  it.each(["Standard", "Glass", "Graphite", "Midnight", "Paper"])(
    "selects %s without changing the light/dark preference",
    async (name) => {
      useThemeStore.setState({ theme: "dark", look: "paper" });
      inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
      expect(screen.getByRole("menuitem", { name: /Appearance/ })).toHaveTextContent("Paper");
      await openSubmenu(/Appearance/);
      expect(screen.getByRole("menuitemradio", { name: "Paper" })).toBeChecked();

      await userEvent.click(screen.getByRole("menuitemradio", { name }));

      expect(env.save).toHaveBeenCalledWith({ look: name.toLowerCase() });
      expect(useThemeStore.getState().theme).toBe("dark");
    },
  );

  it("lets the keyboard select a style", async () => {
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
    await openSubmenu(/Appearance/);
    screen.getByRole("menuitemradio", { name: "Standard" }).focus();
    await userEvent.keyboard("{ArrowDown}{Enter}");
    expect(env.save).toHaveBeenCalledWith({ look: "glass" });
  });

  it("checks no style before mount", async () => {
    env.mounted = false;
    useThemeStore.setState({ look: "midnight" });
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
    await openSubmenu(/Appearance/);
    for (const item of screen.getAllByRole("menuitemradio")) expect(item).not.toBeChecked();
  });
});

describe("LanguageMenu", () => {
  it("lists only the locales the deployment serves", async () => {
    inMenu(<LanguageMenu />);
    expect(screen.getByRole("menuitem", { name: /Language/ })).toHaveTextContent("English");
    await openSubmenu(/Language/);

    const options = await screen.findAllByRole("menuitemradio");
    expect(options.map((option) => option.textContent)).toEqual(["🇬🇧English"]);
    expect(options[0]).toHaveAttribute("aria-checked", "true");
  });

  it("routes the selected locale through the account preference callback", async () => {
    inMenu(<LanguageMenu />);
    await openSubmenu(/Language/);

    await userEvent.click(await screen.findByRole("menuitemradio", { name: /English/ }));

    expect(env.choose).toHaveBeenCalledExactlyOnceWith("en");
  });

  it("keeps the flag's place for a language with no flag, so the names line up", async () => {
    inMenu(<AccountPreferences userId="me" onCustom={vi.fn()} />);
    await openSubmenu(/Language/);

    const flagSlot = (name: string) =>
      screen.getByRole("menuitemradio", { name }).querySelector("span[aria-hidden].shrink-0");
    expect(flagSlot("繁體中文")).toBeEmptyDOMElement();
    expect(flagSlot("简体中文")).toHaveTextContent("🇨🇳");
    expect(flagSlot("繁體中文")?.className).toBe(flagSlot("简体中文")?.className);
  });
});
