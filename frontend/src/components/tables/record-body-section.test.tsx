import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api-client";
import { getRecordBody, updateRecordBody } from "@/lib/tables-api";
import type { RecordBodyRead } from "@/types/tables";
import { RecordBodySection } from "./record-body-section";

vi.mock("@/lib/tables-api", () => ({ getRecordBody: vi.fn(), updateRecordBody: vi.fn() }));
vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));
// The editor is tested on its own; here only the contract the section drives it by.
vi.mock("./record-page-editor", () => ({
  RecordPageEditor: ({
    id,
    label,
    value,
    onChange,
    onCommit,
    onCommitValue,
    disabled,
  }: {
    id: string;
    label: string;
    value: string;
    onChange: (value: string) => void;
    onCommit: () => void;
    onCommitValue: (value: string) => void;
    disabled?: boolean;
  }) => (
    <div>
      <textarea
        id={id}
        aria-label={label}
        value={value}
        disabled={disabled}
        placeholder={value || disabled ? undefined : "Type / for commands"}
        onChange={(event) => onChange(event.target.value)}
      />
      <button type="button" onClick={onCommit}>
        commit
      </button>
      <button type="button" onClick={() => onCommitValue(`${value} (pasted)`)}>
        commit value
      </button>
    </div>
  ),
}));

const get = vi.mocked(getRecordBody);
const update = vi.mocked(updateRecordBody);

function body(overrides: Partial<RecordBodyRead> = {}): RecordBodyRead {
  return {
    record_id: "r1",
    body_markdown: "Hello",
    body_revision: 2,
    access: "write",
    ...overrides,
  };
}

const conflict = () =>
  new ApiError(409, "stale", {
    error: { code: "REVISION_CONFLICT", message: "stale", details: null },
  });

async function renderSection(canEdit = true) {
  const view = render(<RecordBodySection tableId="t1" recordId="r1" canEdit={canEdit} />);
  return view;
}

const editor = () => screen.getByLabelText("Page") as HTMLTextAreaElement;

beforeEach(() => {
  vi.clearAllMocks();
  get.mockResolvedValue(body());
  update.mockImplementation(async (_t, _r, data) =>
    body({ body_markdown: data.body_markdown, body_revision: data.expected_revision + 1 }),
  );
});

describe("RecordBodySection", () => {
  it("loads the page on its own endpoint, prompting when it is empty", async () => {
    get.mockResolvedValue(body({ body_markdown: "" }));
    await renderSection();
    expect(screen.getByText("Loading page...")).toBeTruthy();

    expect(await screen.findByPlaceholderText(/Type \/ for commands/)).toBeTruthy();
    expect(get).toHaveBeenCalledWith("t1", "r1");
    expect(editor()).toBeEnabled();
  });

  it("a reader gets the text disabled, with no prompt to write", async () => {
    get.mockResolvedValue(body({ body_markdown: "", access: "read" }));
    await renderSection();

    await waitFor(() => expect(editor()).toBeDisabled());
    expect(screen.queryByPlaceholderText(/Type \/ for commands/)).toBeNull();
  });

  it("commits an edit on blur against the revision it read, and not an unchanged one", async () => {
    await renderSection();
    await waitFor(() => expect(editor()).toHaveValue("Hello"));

    await userEvent.click(screen.getByRole("button", { name: "commit" }));
    expect(update).not.toHaveBeenCalled();

    fireEvent.change(editor(), { target: { value: "Hello world" } });
    await userEvent.click(screen.getByRole("button", { name: "commit" }));

    await waitFor(() =>
      expect(update).toHaveBeenCalledWith("t1", "r1", {
        body_markdown: "Hello world",
        expected_revision: 2,
      }),
    );
    expect(editor()).toHaveValue("Hello world");
  });

  it("typing autosaves after a pause, saying saving then saved", async () => {
    vi.useFakeTimers();
    try {
      await renderSection();
      await act(async () => {});
      expect(editor()).toHaveValue("Hello");

      fireEvent.change(editor(), { target: { value: "Hello autosaved" } });
      // A second edit inside the pause replaces the pending write.
      fireEvent.change(editor(), { target: { value: "Hello autosaved twice" } });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(799);
      });
      expect(update).not.toHaveBeenCalled();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(update).toHaveBeenCalledTimes(1);
      expect(update).toHaveBeenCalledWith("t1", "r1", {
        body_markdown: "Hello autosaved twice",
        expected_revision: 2,
      });
      expect(screen.getByText("Saved")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it("a pasted value commits as itself; newer typing during the write is kept", async () => {
    let land!: (value: RecordBodyRead) => void;
    update.mockReturnValue(
      new Promise((resolve) => {
        land = resolve;
      }),
    );
    await renderSection();
    await waitFor(() => expect(editor()).toHaveValue("Hello"));

    await userEvent.click(screen.getByRole("button", { name: "commit value" }));
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith("t1", "r1", {
        body_markdown: "Hello (pasted)",
        expected_revision: 2,
      }),
    );
    fireEvent.change(editor(), { target: { value: "typed meanwhile" } });
    await act(async () => land(body({ body_markdown: "Hello (pasted)", body_revision: 3 })));

    expect(editor()).toHaveValue("typed meanwhile");
  });

  it("a conflict keeps the draft and offers saving it over the latest revision", async () => {
    update.mockRejectedValueOnce(conflict());
    await renderSection();
    await waitFor(() => expect(editor()).toHaveValue("Hello"));

    fireEvent.change(editor(), { target: { value: "mine" } });
    await userEvent.click(screen.getByRole("button", { name: "commit" }));
    expect(await screen.findByText(/Someone else changed this page/)).toBeTruthy();
    expect(editor()).toHaveValue("mine");

    get.mockResolvedValue(body({ body_markdown: "theirs", body_revision: 5 }));
    await userEvent.click(screen.getByRole("button", { name: "Save my text over theirs" }));

    await waitFor(() =>
      expect(update).toHaveBeenLastCalledWith("t1", "r1", {
        body_markdown: "mine",
        expected_revision: 5,
      }),
    );
    await waitFor(() => expect(screen.queryByText(/Someone else changed/)).toBeNull());
  });

  it("discarding a conflict takes the latest text instead", async () => {
    update.mockRejectedValueOnce(conflict());
    await renderSection();
    await waitFor(() => expect(editor()).toHaveValue("Hello"));

    fireEvent.change(editor(), { target: { value: "mine" } });
    await userEvent.click(screen.getByRole("button", { name: "commit" }));
    await screen.findByText(/Someone else changed this page/);

    get.mockResolvedValue(body({ body_markdown: "theirs", body_revision: 5 }));
    await userEvent.click(screen.getByRole("button", { name: "Discard mine" }));

    await waitFor(() => expect(editor()).toHaveValue("theirs"));
    expect(screen.queryByText(/Someone else changed/)).toBeNull();
  });

  it("a failed reread during a conflict says so and keeps the choice on screen", async () => {
    update.mockRejectedValueOnce(conflict());
    await renderSection();
    await waitFor(() => expect(editor()).toHaveValue("Hello"));

    fireEvent.change(editor(), { target: { value: "mine" } });
    await userEvent.click(screen.getByRole("button", { name: "commit" }));
    await screen.findByText(/Someone else changed this page/);

    get.mockRejectedValue(new Error("offline"));
    await userEvent.click(screen.getByRole("button", { name: "Save my text over theirs" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(screen.getByText(/Someone else changed this page/)).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "Discard mine" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(2));
    expect(editor()).toHaveValue("mine");
  });

  it("a refused write that is not a conflict is said under the editor", async () => {
    update.mockRejectedValue(new Error("too long"));
    await renderSection();
    await waitFor(() => expect(editor()).toHaveValue("Hello"));

    fireEvent.change(editor(), { target: { value: "mine" } });
    await userEvent.click(screen.getByRole("button", { name: "commit" }));

    expect(await screen.findByText(/Your page was not saved/)).toBeTruthy();
    expect(toast.error).toHaveBeenCalled();
  });

  it("a page that cannot be loaded is toasted, not silently blank", async () => {
    get.mockRejectedValue(new Error("gone"));
    await renderSection();

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(screen.getByText("Loading page...")).toBeTruthy();
  });

  it("an answer landing after the sheet closed touches nothing", async () => {
    let land!: (value: RecordBodyRead) => void;
    let refuse!: (error: Error) => void;
    get.mockReturnValueOnce(
      new Promise((resolve) => {
        land = resolve;
      }),
    );
    const first = await renderSection();
    first.unmount();
    await act(async () => land(body()));

    get.mockReturnValueOnce(
      new Promise((_resolve, reject) => {
        refuse = reject;
      }),
    );
    const second = await renderSection();
    second.unmount();
    await act(async () => refuse(new Error("late")));

    expect(toast.error).not.toHaveBeenCalled();
  });
});
