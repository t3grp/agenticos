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
  push: vi.fn(),
  save: vi.fn(),
  choose: vi.fn(),
}));

vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));

vi.mock("@/hooks/use-user-appearance", () => ({
  useUserAppearance: () => ({ preferences: {}, pending: false, save: env.save }),
}));

vi.mock("@/hooks/use-phone-layout", () => ({ usePhoneLayout: () => env.phone }));
vi.mock("@/hooks/use-mounted", () => ({ useMounted: () => env.mounted }));
vi.mock("@/hooks/use-choose-locale", () => ({ useChooseLocale: () => env.choose }));
vi.mock("@/lib/locale-navigation", () => ({
  usePathname: () => "/agents",
  useRouter: () => ({ push: env.push }),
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
      inMenu(<AccountPreferences />);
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
    inMenu(<AccountPreferences />);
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
    inMenu(<AccountPreferences />);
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
    inMenu(<AccountPreferences />);
    expect(screen.queryByRole("menuitem", { name: /Language/ })).toBeNull();
    await openSubmenu(/Appearance/);
    expect(screen.getByRole("menuitemradio", { name: "Dark" })).toBeVisible();
  });

  it("switches the theme", async () => {
    inMenu(<AccountPreferences />);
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
    inMenu(<AccountPreferences />);

    expect(screen.getByRole("menuitem", { name: /Appearance/ })).not.toHaveTextContent("Dark");
  });

  it.each(["Standard", "Glass", "Graphite", "Midnight", "Paper"])(
    "selects %s without changing the light/dark preference",
    async (name) => {
      useThemeStore.setState({ theme: "dark", look: "paper" });
      inMenu(<AccountPreferences />);
      expect(screen.getByRole("menuitem", { name: /Appearance/ })).toHaveTextContent("Paper");
      await openSubmenu(/Appearance/);
      expect(screen.getByRole("menuitemradio", { name: "Paper" })).toBeChecked();

      await userEvent.click(screen.getByRole("menuitemradio", { name }));

      expect(env.save).toHaveBeenCalledWith({ look: name.toLowerCase() });
      expect(useThemeStore.getState().theme).toBe("dark");
    },
  );

  it("lets the keyboard select a style", async () => {
    inMenu(<AccountPreferences />);
    await openSubmenu(/Appearance/);
    screen.getByRole("menuitemradio", { name: "Standard" }).focus();
    await userEvent.keyboard("{ArrowDown}{Enter}");
    expect(env.save).toHaveBeenCalledWith({ look: "glass" });
  });

  it("checks no style before mount", async () => {
    env.mounted = false;
    useThemeStore.setState({ look: "midnight" });
    inMenu(<AccountPreferences />);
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
});
