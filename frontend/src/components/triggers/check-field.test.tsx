import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { CheckField, parseCheckTimeout } from "./check-field";

describe("routine check gate field", () => {
  it("shows the timeout only once a command is present", async () => {
    const onCommand = vi.fn();
    const onTimeout = vi.fn();
    const { rerender } = render(
      <CheckField
        command=""
        onCommandChange={onCommand}
        timeoutSeconds="30"
        onTimeoutChange={onTimeout}
      />,
    );
    expect(screen.getByLabelText(/Check before running/)).toBeVisible();
    expect(screen.queryByLabelText(/Check timeout/)).not.toBeInTheDocument();

    rerender(
      <CheckField
        command="test -f report.csv"
        onCommandChange={onCommand}
        timeoutSeconds="30"
        onTimeoutChange={onTimeout}
      />,
    );
    const timeout = screen.getByLabelText(/Check timeout/);
    expect(timeout).toHaveValue(30);
    await userEvent.clear(timeout);
    await userEvent.type(timeout, "45");
    expect(onTimeout).toHaveBeenCalled();
  });

  it("bounds the timeout the API accepts", () => {
    expect(parseCheckTimeout("30")).toBe(30);
    expect(parseCheckTimeout("300")).toBe(300);
    expect(parseCheckTimeout("301")).toBeNull();
    expect(parseCheckTimeout("0")).toBeNull();
    expect(parseCheckTimeout("soon")).toBeNull();
  });
});
