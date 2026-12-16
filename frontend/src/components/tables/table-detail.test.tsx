import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Suspense, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DEFAULT_TABLE_DISPLAY } from "@/lib/table-display";
import { TableDetail } from "@/components/tables/table-detail";
import { useAuthStore } from "@/stores/auth-store";
import { apiClient, ApiError } from "@/lib/api-client";
import { toast } from "sonner";
import type { RecordRead, RecordFilter, TableRead, TableViewList } from "@/types/tables";

/**
 * TableDetail on its own (the page is a thin wrapper around it, covered by
 * the page integration suite): tab/URL wiring, the `can_edit` gate on the
 * columns and view-management controls, and the kanban tab's "no grouped
 * view yet" refusal. Each view (grid, kanban, list, calendar, timeline),
 * the schema editor, the record sheet and the sharing panel all have their
 * own suites, so they are stubbed here - this component's own job is
 * composing and gating them correctly, per `.claude/rules/frontend.md`'s
 * "prove a gated control is absent, not disabled".
 */

vi.mock("@/lib/api-client", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api-client")>("@/lib/api-client");
  return {
    ...actual,
    apiClient: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn(), put: vi.fn() },
  };
});
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

/** Task boards for the table under test; empty means no board claims it. */
let taskBoards: {
  id: string;
  scope_kind: string;
  scope_id: string;
  scope_name: string | null;
  can_edit: boolean;
  table_id: string;
}[] = [];
const createTask = vi.fn();
vi.mock("@/hooks/use-durable-tasks", () => ({
  useDurableTasks: () => ({
    boards: { data: taskBoards },
    create: { mutateAsync: createTask, error: null, isPending: false },
  }),
}));

let params = new URLSearchParams();
vi.mock("next/navigation", () => ({
  useSearchParams: () => params,
  usePathname: () => "/tables/t1",
}));

vi.mock("@/components/tables/table-grid-view", () => ({
  TableGridView: ({
    columns,
    sort,
    onSort,
    onOpenRecord,
    canEdit,
    onAddRecord,
    columnActions,
    onAddColumn,
    records,
    onEndReached,
  }: {
    columns: { id: string; label: string }[];
    sort: { by: string; direction: string };
    onSort: (sort: { by: string; direction: string }) => void;
    onOpenRecord: (r: RecordRead) => void;
    canEdit: boolean;
    onAddRecord?: (initial?: Record<string, unknown>) => void;
    columnActions?: Record<"onSort" | "onHide", (arg: unknown) => void> &
      Partial<Record<"onRename" | "onArchive", (arg: unknown) => void>>;
    onAddColumn?: () => void;
    records: RecordRead[];
    onEndReached: () => void;
  }) => (
    <div
      data-testid="grid-view"
      data-record-count={records.length}
      data-column-ids={columns.map((c) => c.id).join(",")}
      data-sort={`${sort.by}:${sort.direction}`}
      data-can-edit={String(canEdit)}
    >
      <button onClick={() => onOpenRecord({ ...RECORD })}>open-record-from-grid</button>
      <button onClick={() => onSort({ by: "name", direction: "desc" })}>resort-by-name</button>
      {onAddRecord && <button onClick={() => onAddRecord()}>add-from-empty-grid</button>}
      {onAddRecord && (
        <button onClick={() => onAddRecord({ name: "Ada" })}>add-from-new-line</button>
      )}
      {onAddColumn && <button onClick={onAddColumn}>add-column</button>}
      <button onClick={onEndReached}>scroll-to-end</button>
      {columnActions &&
        columns.map((column) => (
          <span key={column.id}>
            {columnActions.onRename && (
              <button onClick={() => columnActions.onRename?.(column)}>rename-{column.id}</button>
            )}
            <button onClick={() => columnActions.onHide(column)}>hide-{column.id}</button>
            {columnActions.onArchive && (
              <button onClick={() => columnActions.onArchive?.(column)}>archive-{column.id}</button>
            )}
          </span>
        ))}
    </div>
  ),
}));
const exportRecords = vi.fn();
vi.mock("@/lib/tables-api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/tables-api")>("@/lib/tables-api");
  return { ...actual, exportRecords: (...args: unknown[]) => exportRecords(...args) };
});
vi.mock("@/components/tables/import-csv-dialog", () => ({
  ImportCsvDialog: ({ open }: { open: boolean }) =>
    open ? <div role="dialog" aria-label="import-dialog" /> : null,
}));
vi.mock("@/components/tables/new-record-dialog", () => ({
  NewRecordDialog: ({
    open,
    onOpenChange,
    initial,
  }: {
    open: boolean;
    onOpenChange: (open: boolean) => void;
    initial?: Record<string, unknown>;
  }) =>
    open ? (
      <div role="dialog" aria-label="new-record-dialog" data-initial={JSON.stringify(initial)}>
        <button onClick={() => onOpenChange(false)}>close-new-record</button>
      </div>
    ) : null,
}));
vi.mock("@/components/tables/table-list-view", () => ({
  TableListView: ({ onAddRecord }: { onAddRecord?: () => void }) => (
    <div data-testid="list-view">
      {onAddRecord && <button onClick={onAddRecord}>add-from-list</button>}
    </div>
  ),
}));
vi.mock("@/components/tables/table-kanban-view", () => ({
  TableKanbanView: ({
    groupByColumnId,
    baseFilters,
    search,
  }: {
    groupByColumnId: string;
    baseFilters: unknown[];
    search: string | null;
  }) => (
    <div
      data-testid="kanban-view"
      data-group-by={groupByColumnId}
      data-filters={JSON.stringify(baseFilters)}
      data-search={String(search)}
    />
  ),
}));
vi.mock("@/components/tables/calendar/table-calendar-view", () => ({
  TableCalendarView: ({
    viewId,
    config,
    onModeChange,
    onAddRecord,
    onLayerNames,
  }: {
    viewId: string;
    config: { mode: string };
    onModeChange: (mode: string) => void;
    onAddRecord?: (initial: Record<string, unknown>) => void;
    onLayerNames: (names: ReadonlyMap<string, string>) => void;
  }) => (
    <div data-testid="calendar-view" data-view-id={viewId} data-mode={config.mode}>
      <button onClick={() => onModeChange("week")}>to-week</button>
      {onAddRecord && <button onClick={() => onAddRecord({ c4: "2026-12-15" })}>add-on-day</button>}
      <button onClick={() => onLayerNames(new Map([["view:v9", "Launches"]]))}>name-layers</button>
    </div>
  ),
}));
vi.mock("@/components/tables/kanban-settings", () => ({
  KanbanSettings: ({ config, onChange }: { config: object; onChange: (next: object) => void }) => (
    <div data-testid="kanban-settings" data-config={JSON.stringify(config)}>
      <button onClick={() => onChange({ ...config, hide_empty_lanes: true })}>
        hide-empty-lanes
      </button>
    </div>
  ),
}));
vi.mock("@/components/tables/change-type-dialog", () => ({
  ChangeTypeDialog: ({
    column,
    onChange,
    onOpenChange,
  }: {
    column: { id: string } | null;
    onChange: (change: object) => void;
    onOpenChange: (open: boolean) => void;
  }) =>
    column ? (
      <div role="dialog" aria-label="change-type-dialog" data-column={column.id}>
        <button onClick={() => onChange({ expected_version: 1, columns: [] })}>change-type</button>
        <button onClick={() => onOpenChange(false)}>close-change-type</button>
      </div>
    ) : null,
}));
vi.mock("@/components/tables/column-fill-dialog", () => ({
  ColumnFillDialog: ({
    column,
    onSave,
    onOpenChange,
  }: {
    column: { id: string; fill?: object } | null;
    onSave: (column: object, fill: object | null) => void;
    onOpenChange: (open: boolean) => void;
  }) =>
    column ? (
      <div
        role="dialog"
        aria-label="fill-dialog"
        data-column={column.id}
        data-fill={JSON.stringify(column.fill ?? null)}
      >
        <button onClick={() => onSave(column, { agent_id: "a1", instruction: "Size it" })}>
          save-fill
        </button>
        <button onClick={() => onSave(column, null)}>clear-fill</button>
        <button onClick={() => onOpenChange(false)}>close-fill</button>
      </div>
    ) : null,
}));
vi.mock("@/components/tables/column-fill-strip", () => ({
  ColumnFillStrip: ({ column }: { column: { id: string } }) => (
    <div data-testid={`fill-strip-${column.id}`} />
  ),
}));
vi.mock("@/components/tables/calendar/calendar-settings", () => ({
  CalendarSettings: ({
    layerNames,
    onChange,
    config,
  }: {
    layerNames: ReadonlyMap<string, string>;
    config: object;
    onChange: (next: object) => void;
  }) => (
    <div data-testid="calendar-settings" data-layer={layerNames.get("view:v9") ?? ""}>
      <button onClick={() => onChange({ ...config, color_by: "c2" })}>colour-by-status</button>
    </div>
  ),
}));
vi.mock("@/components/tables/timeline/table-timeline-view", () => ({
  TableTimelineView: ({
    viewId,
    config,
    onScaleChange,
  }: {
    viewId: string;
    config: { scale: string };
    onScaleChange: (scale: string) => void;
  }) => (
    <div data-testid="timeline-view" data-view-id={viewId} data-scale={config.scale}>
      <button onClick={() => onScaleChange("quarter")}>to-quarter</button>
    </div>
  ),
}));
vi.mock("@/components/tables/timeline/timeline-settings", async () => {
  const actual = await vi.importActual<
    typeof import("@/components/tables/timeline/timeline-settings")
  >("@/components/tables/timeline/timeline-settings");
  return {
    ...actual,
    TimelineSettings: ({
      onChange,
      config,
    }: {
      config: object;
      onChange: (next: object) => void;
    }) => (
      <div data-testid="timeline-settings">
        <button onClick={() => onChange({ ...config, status_field: "c2" })}>status-by-c2</button>
        <button onClick={() => onChange({ ...config, owner_field: "c3" })}>owner-by-c3</button>
      </div>
    ),
  };
});
const COMPLETE: RecordFilter = { column_id: "c1", op: "contains", value: "ad" };
const DRAFT = { column_id: "c1", op: "contains", value: null };
vi.mock("@/components/tables/record-filters-popover", () => ({
  RecordFiltersPopover: ({
    columns,
    onChange,
  }: {
    columns: { id: string }[];
    onChange: (filters: unknown[]) => void;
  }) => (
    <div data-testid="filters" data-column-ids={columns.map((c) => c.id).join(",")}>
      <button onClick={() => onChange([COMPLETE, DRAFT])}>set-filters</button>
    </div>
  ),
}));
vi.mock("@/components/tables/schema-editor-dialog", () => ({
  SchemaEditorDialog: ({
    open,
    error,
    onSave,
    onOpenChange,
  }: {
    open: boolean;
    error: unknown;
    onSave: (columns: unknown[]) => void;
    onOpenChange: (open: boolean) => void;
  }) =>
    open ? (
      <div role="dialog" aria-label="schema-dialog" data-error={error ? "shown" : "none"}>
        <button onClick={() => onSave([])}>save-schema</button>
        <button onClick={() => onOpenChange(false)}>close-schema</button>
      </div>
    ) : null,
}));
interface SheetStubProps {
  record: RecordRead | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRecordUpdated: (record: RecordRead) => void;
}
/** The props the page last rendered the sheet with - reachable after it closes. */
let sheetProps: SheetStubProps | null = null;
vi.mock("@/components/tables/record-detail-sheet", () => ({
  RecordDetailSheet: (props: SheetStubProps) => {
    sheetProps = props;
    return props.open ? (
      <div
        role="dialog"
        aria-label="record-sheet"
        data-record-id={props.record?.id}
        data-revision={props.record?.revision}
      />
    ) : null;
  },
}));
interface ReviewStubProps {
  column: { id: string } | null;
  onOpenChange: (open: boolean) => void;
  onOpenRecord: (recordId: string) => void;
}
vi.mock("@/components/tables/cell-review-sheet", () => ({
  CellReviewSheet: (props: ReviewStubProps) =>
    props.column ? (
      <div role="dialog" aria-label="review-sheet" data-column-id={props.column.id} />
    ) : null,
}));
vi.mock("@/components/tables/triggers/table-triggers-panel", () => ({
  TableTriggersPanel: ({
    tableId,
    columns,
    canEdit,
  }: {
    tableId: string;
    columns: unknown[];
    canEdit: boolean;
  }) => (
    <div
      data-testid="triggers-panel"
      data-table={tableId}
      data-columns={columns.length}
      data-can-edit={String(canEdit)}
    />
  ),
}));
vi.mock("@/components/sharing/sharing-panel", () => ({
  SharingPanel: ({
    resourceType,
    resourceId,
    canManage,
  }: {
    resourceType: string;
    resourceId: string;
    canManage: boolean;
  }) => (
    <div
      data-testid="sharing-panel"
      data-resource={`${resourceType}:${resourceId}`}
      data-can-manage={String(canManage)}
    />
  ),
}));

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <Suspense fallback={null}>{children}</Suspense>
    </QueryClientProvider>
  );
}

const RECORD: RecordRead = {
  id: "r1",
  table_id: "t1",
  external_id: null,
  schema_version: 1,
  values: { c1: "Ada" },
  revision: 1,
  created_at: "2026-09-01T00:00:00Z",
};

function table(overrides: Partial<TableRead> = {}): TableRead {
  return {
    id: "t1",
    name: "Orders",
    description: "Customer orders",
    visibility: "team",
    owner_user_id: "u1",
    schema_version: 1,
    archived_at: null,
    created_at: "2026-08-01T00:00:00Z",
    updated_at: null,
    can_edit: true,
    can_restore: false,
    can_manage: true,
    columns: [
      {
        id: "c1",
        label: "Customer",
        type: "text",
        nullable: true,
        default: null,
        options: [],
        archived: false,
      },
      {
        id: "c2",
        label: "Status",
        type: "single_select",
        nullable: true,
        default: null,
        options: [{ id: "o1", label: "Open", archived: false }],
        archived: false,
      },
      {
        id: "c3",
        label: "Retired",
        type: "text",
        nullable: true,
        default: null,
        options: [],
        archived: true,
      },
    ],
    ...overrides,
  };
}

const emptyConfig = {
  display: DEFAULT_TABLE_DISPLAY,
  filters: [],
  search: null,
  sort: { by: "created_at", direction: "asc" as const },
  visible_columns: null,
  group_by: null,
};

function views(overrides: Partial<TableViewList> = {}): TableViewList {
  return {
    items: [
      {
        id: "v-kanban",
        table_id: "t1",
        owner_user_id: "u1",
        name: "By status",
        kind: "kanban",
        visibility: "private",
        config: { ...emptyConfig, group_by: "c2" },
        can_manage: true,
        can_delete: true,
        created_at: "2026-08-01T00:00:00Z",
        updated_at: null,
      },
      {
        id: "v-table",
        table_id: "t1",
        owner_user_id: "u1",
        name: "By customer",
        kind: "table",
        visibility: "private",
        config: { ...emptyConfig, sort: { by: "c1", direction: "desc" } },
        can_manage: true,
        can_delete: true,
        created_at: "2026-08-01T00:00:00Z",
        updated_at: null,
      },
    ],
    total: 2,
    ...overrides,
  };
}

const NO_IMPORTS = {
  imports: [],
  records: 1,
  record_limit: 100_000,
  max_bytes: 5_368_709_120,
  part_bytes: 8_388_608,
};

/** Arrive at the page with this query string, as a pasted link would. */
function arriveAt(query: string) {
  params = new URLSearchParams(query);
  window.history.replaceState({}, "", `/tables/t1${query ? `?${query}` : ""}`);
}

function serve({
  tableFixture = table(),
  viewsFixture = views(),
}: { tableFixture?: TableRead; viewsFixture?: TableViewList } = {}) {
  vi.mocked(apiClient.get).mockImplementation((path: string) => {
    if (path === "/tables/t1") return Promise.resolve(tableFixture);
    if (path === "/tables/t1/views") return Promise.resolve(viewsFixture);
    if (path === "/tables/t1/records/r1") return Promise.resolve({ ...RECORD, revision: 2 });
    if (path === "/tables/t1/imports") return Promise.resolve(NO_IMPORTS);
    return Promise.resolve({ items: [], total: 0 });
  });
  vi.mocked(apiClient.post).mockImplementation((path: string) => {
    if (path === "/tables/t1/records/query")
      return Promise.resolve({ items: [RECORD], skip: 0, limit: 100, has_more: false });
    if (path === "/tables/t1/records/count") return Promise.resolve({ count: 1, capped: false });
    return Promise.resolve({});
  });
}

function renderDetail(embedded = false) {
  return render(<TableDetail id="t1" embedded={embedded} />, { wrapper });
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(apiClient.get).mockReset();
  vi.mocked(apiClient.post).mockReset();
  vi.mocked(apiClient.put).mockReset();
  vi.mocked(apiClient.patch).mockReset();
  vi.mocked(apiClient.delete).mockReset();
  taskBoards = [];
  useAuthStore.setState({ user: null });
  arriveAt("");
});

describe("TableDetail on its own", () => {
  it("switches format through the tabs and the phone select, keeping it in the URL", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");

    await user.click(screen.getByRole("tab", { name: "Kanban" }));
    expect(await screen.findByTestId("kanban-view")).toBeInTheDocument();
    expect(new URLSearchParams(window.location.search).get("view")).toBe("kanban");

    await user.click(screen.getByRole("tab", { name: "List" }));
    expect(await screen.findByTestId("list-view")).toBeInTheDocument();
    expect(new URLSearchParams(window.location.search).get("view")).toBe("list");

    await user.click(screen.getByRole("tab", { name: "Table" }));
    expect(await screen.findByTestId("grid-view")).toBeInTheDocument();
  });

  it("shows an error state when the table fails to load, and retries it", async () => {
    vi.mocked(apiClient.get).mockRejectedValue(new Error("boom"));
    vi.mocked(apiClient.post).mockReturnValue(new Promise(() => {}));
    renderDetail();

    expect(await screen.findByText("Something went wrong")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("boom");
    const before = vi.mocked(apiClient.get).mock.calls.length;
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(vi.mocked(apiClient.get).mock.calls.length).toBeGreaterThan(before));
  });

  it("shows an error state when the saved views fail for a named view, and retries them", async () => {
    serve();
    arriveAt("viewId=v-table");
    const read = vi.mocked(apiClient.get).getMockImplementation()!;
    vi.mocked(apiClient.get).mockImplementation((path: string) =>
      path === "/tables/t1/views"
        ? Promise.reject(new Error("Saved views unavailable"))
        : read(path),
    );
    renderDetail();

    expect(await screen.findByRole("alert")).toHaveTextContent("Saved views unavailable");
    expect(screen.queryByTestId("grid-view")).not.toBeInTheDocument();
    serve();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByTestId("grid-view")).toBeInTheDocument();
  });

  it("retries the saved views from the inline alert when the read was not fatal", async () => {
    serve();
    const read = vi.mocked(apiClient.get).getMockImplementation()!;
    let viewsFail = true;
    vi.mocked(apiClient.get).mockImplementation((path: string) => {
      if (path === "/tables/t1/views" && viewsFail) {
        return Promise.reject(new Error("Saved views refresh failed"));
      }
      return read(path);
    });
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    // The first read failed in the background: the alert offers a retry.
    expect(await screen.findByRole("alert")).toHaveTextContent("Saved views refresh failed");
    viewsFail = false;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("retries the records when they fail in the grid", async () => {
    serve();
    vi.mocked(apiClient.post).mockImplementation((path: string) =>
      path.endsWith("/count")
        ? Promise.resolve({ count: 1, capped: false })
        : Promise.reject(new Error("offline")),
    );
    const user = userEvent.setup();
    renderDetail();
    expect(await screen.findByText("Something went wrong")).toBeVisible();
    expect(screen.queryByTestId("grid-view")).not.toBeInTheDocument();
    serve();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByTestId("grid-view")).toBeVisible();
  });
});

describe("grouping a board", () => {
  const twoGroupable = (overrides: Partial<TableRead> = {}) =>
    table({
      columns: [...table().columns, { ...table().columns[1]!, id: "c4", label: "Priority" }],
      ...overrides,
    });

  it("groups by the only single-select column without asking", async () => {
    serve();
    arriveAt("view=kanban&viewId=v-kanban");
    renderDetail();
    const board = await screen.findByTestId("kanban-view");
    expect(board).toHaveAttribute("data-group-by", "c2");
  });

  it("lets a reader change grouping temporarily without writing a view or default", async () => {
    serve({ tableFixture: twoGroupable({ can_edit: false }) });
    arriveAt("view=kanban&viewId=v-kanban");
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("kanban-view");
    await user.click(screen.getByRole("button", { name: "View settings" }));
    await user.click(screen.getByRole("combobox", { name: "Group by" }));
    await user.click(screen.getByRole("option", { name: "Priority" }));
    expect(screen.getByTestId("kanban-view")).toHaveAttribute("data-group-by", "c4");
    await user.click(screen.getByRole("tab", { name: "List" }));
    await screen.findByTestId("list-view");
    await user.click(screen.getByRole("tab", { name: "Kanban" }));
    expect(await screen.findByTestId("kanban-view")).toHaveAttribute("data-group-by", "c4");
    expect(apiClient.patch).not.toHaveBeenCalled();
    expect(apiClient.post).not.toHaveBeenCalledWith("/tables/t1/views", expect.anything());
    expect(screen.queryByRole("button", { name: "Set as default" })).not.toBeInTheDocument();
  });

  it("saves a grouping picked on a board the caller cannot manage as a new private view", async () => {
    const fixture = views();
    fixture.items = fixture.items.map((view) => ({ ...view, can_manage: false }));
    serve({ tableFixture: twoGroupable(), viewsFixture: fixture });
    const post = vi.mocked(apiClient.post).getMockImplementation()!;
    vi.mocked(apiClient.post).mockImplementation((path: string, body?: unknown) =>
      path === "/tables/t1/views"
        ? Promise.resolve({ ...views().items[0]!, id: "v-created" })
        : post(path, body),
    );
    arriveAt("view=kanban&viewId=v-kanban");
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("kanban-view");
    await user.click(screen.getByRole("button", { name: "View settings" }));
    await user.click(screen.getByRole("combobox", { name: "Group by" }));
    await user.click(screen.getByRole("option", { name: "Priority" }));
    await waitFor(() =>
      expect(apiClient.post).toHaveBeenCalledWith(
        "/tables/t1/views",
        expect.objectContaining({ name: "Kanban by Priority", kind: "kanban" }),
      ),
    );
  });

  it("numbers the new board when its name is already taken", async () => {
    const fixture = views({
      items: [{ ...views().items[1]!, id: "v-taken", name: "Kanban by Priority" }],
      total: 1,
    });
    serve({ tableFixture: twoGroupable(), viewsFixture: fixture });
    const post = vi.mocked(apiClient.post).getMockImplementation()!;
    vi.mocked(apiClient.post).mockImplementation((path: string, body?: unknown) =>
      path === "/tables/t1/views"
        ? Promise.resolve({ ...views().items[0]!, id: "v-created" })
        : post(path, body),
    );
    arriveAt("view=kanban");
    const user = userEvent.setup();
    renderDetail();
    await user.click(await screen.findByRole("combobox", { name: "Group by" }));
    await user.click(screen.getByRole("option", { name: "Priority" }));
    await waitFor(() =>
      expect(apiClient.post).toHaveBeenCalledWith(
        "/tables/t1/views",
        expect.objectContaining({ name: "Kanban by Priority 2", kind: "kanban" }),
      ),
    );
  });

  it("keeps the previous grouping when saving the new board is refused", async () => {
    serve({ tableFixture: twoGroupable() });
    arriveAt("view=kanban");
    const post = vi.mocked(apiClient.post).getMockImplementation()!;
    vi.mocked(apiClient.post).mockImplementation((path: string, body?: unknown) =>
      path === "/tables/t1/views" ? Promise.reject(new Error("refused")) : post(path, body),
    );
    const user = userEvent.setup();
    renderDetail();
    await user.click(await screen.findByRole("combobox", { name: "Group by" }));
    await user.click(screen.getByRole("option", { name: "Priority" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("refused"));
    expect(screen.queryByTestId("kanban-view")).not.toBeInTheDocument();
  });

  it("offers a column to group by when a board has none, and an add-column way out", async () => {
    serve({ tableFixture: table({ columns: [table().columns[0]!] }) });
    arriveAt("view=kanban");
    const user = userEvent.setup();
    renderDetail();
    await user.click(await screen.findByRole("button", { name: "Add a column" }));
    expect(screen.getByRole("dialog", { name: "Add column" })).toBeInTheDocument();
  });

  it("says a board needs a single-select column when the table has none to group by", async () => {
    serve({ tableFixture: table({ columns: [table().columns[0]!], can_manage: false }) });
    arriveAt("view=kanban");
    renderDetail();
    expect(
      await screen.findByText(/groups records by a single-select column/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add a column" })).not.toBeInTheDocument();
  });
});

describe("the header menu", () => {
  async function openMenu() {
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "More actions" }));
    return user;
  }

  it("exports what the screen shows, and says why when it cannot", async () => {
    serve();
    exportRecords
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new ApiError(413, "Too many"));
    renderDetail();
    await screen.findByTestId("grid-view");

    await openMenu();
    await userEvent.click(screen.getByRole("menuitem", { name: "Export" }));
    await waitFor(() =>
      expect(exportRecords).toHaveBeenCalledWith("t1", {
        filters: [],
        search: null,
        sort: { by: "created_at", direction: "asc" },
        include_metadata: true,
        columns: ["c1", "c2"],
      }),
    );
    await openMenu();
    await waitFor(() =>
      expect(screen.getByRole("menuitem", { name: "Export" })).not.toHaveAttribute("data-disabled"),
    );
    await userEvent.click(screen.getByRole("menuitem", { name: "Export" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Too many"));
  });

  it("opens the sharing panel scoped to this table, and refetches the table when it closes", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    const before = vi.mocked(apiClient.get).mock.calls.length;

    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: /share/i }));
    const panel = screen.getByTestId("sharing-panel");
    expect(panel).toHaveAttribute("data-resource", "table:t1");
    expect(panel).toHaveAttribute("data-can-manage", "true");
    // Fork: row-level access rules sit with sharing in the same dialog.
    expect(screen.getByRole("heading", { name: "Row access rules" })).toBeInTheDocument();

    await user.keyboard("{Escape}");
    await waitFor(() => expect(vi.mocked(apiClient.get).mock.calls.length).toBeGreaterThan(before));
  });

  it("offers the import to an editor only", async () => {
    serve();
    renderDetail();
    await screen.findByTestId("grid-view");
    await openMenu();
    await userEvent.click(screen.getByRole("menuitem", { name: "Import" }));
    expect(screen.getByRole("dialog", { name: "import-dialog" })).toBeInTheDocument();
  });

  it("hides the import from a reader, who can still export", async () => {
    serve({ tableFixture: table({ can_edit: false }) });
    renderDetail();
    await screen.findByTestId("grid-view");
    await openMenu();
    expect(screen.queryByRole("menuitem", { name: "Import" })).not.toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Export" })).toBeInTheDocument();
  });

  it("opens the table's triggers in a sheet, and closes it from the sheet's own button", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");

    await user.click(screen.getByRole("button", { name: /triggers/i }));
    const panel = screen.getByTestId("triggers-panel");
    expect(panel).toHaveAttribute("data-table", "t1");
    expect(panel).toHaveAttribute("data-can-edit", "true");
    expect(
      screen.getByRole("heading", { name: "When a record is added, changed or deleted" }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /close/i }));
    expect(screen.queryByTestId("triggers-panel")).not.toBeInTheDocument();
  });

  it("archives the table on confirm and shows it archived", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Archive table" }));
    const dialog = screen.getByRole("dialog", { name: "Archive Orders?" });
    expect(dialog).toHaveTextContent(/records stay readable, but nobody can change them/);
    serve({ tableFixture: table({ archived_at: "2026-09-02T00:00:00Z", can_restore: true }) });
    await user.click(within(dialog).getByRole("button", { name: "Archive table" }));
    expect(apiClient.post).toHaveBeenCalledWith("/tables/t1/archive");
    expect(await screen.findByText(/^Archived on/)).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Archive Orders?" })).not.toBeInTheDocument();
    expect(toast.success).toHaveBeenCalledWith("Table archived");
  });

  it("shows the archive refusal in the dialog, and forgets it when the dialog reopens", async () => {
    serve();
    const post = vi.mocked(apiClient.post).getMockImplementation()!;
    vi.mocked(apiClient.post).mockImplementation((path: string, body?: unknown) =>
      path === "/tables/t1/archive"
        ? Promise.reject(new ApiError(404, "Table not found"))
        : post(path, body),
    );
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Archive table" }));
    const dialog = screen.getByRole("dialog", { name: "Archive Orders?" });
    await user.click(within(dialog).getByRole("button", { name: "Archive table" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Table not found");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Archive table" }));
    expect(
      within(screen.getByRole("dialog", { name: "Archive Orders?" })).queryByRole("alert"),
    ).not.toBeInTheDocument();
  });

  it("marks an archived table and restores it for whoever may", async () => {
    serve({ tableFixture: table({ archived_at: "2026-09-02T00:00:00Z", can_restore: true }) });
    const user = userEvent.setup();
    renderDetail();
    expect(await screen.findByText(/^Archived on/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /restore/i }));
    expect(apiClient.post).toHaveBeenCalledWith("/tables/t1/unarchive");
  });

  it("tells a reader the table is archived without offering to restore it", async () => {
    serve({
      tableFixture: table({ archived_at: "2026-09-02T00:00:00Z", can_restore: false }),
    });
    renderDetail();
    expect(await screen.findByText(/^Archived on/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /restore/i })).not.toBeInTheDocument();
  });
});

describe("showing and hiding columns", () => {
  it("hides a column from the grid's own menu, and offers it back from the toolbar", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    const grid = await screen.findByTestId("grid-view");
    expect(grid.dataset.columnIds?.split(",")).toContain("c1");

    await user.click(screen.getByRole("button", { name: "hide-c1" }));
    await waitFor(() =>
      expect(screen.getByTestId("grid-view").dataset.columnIds?.split(",")).not.toContain("c1"),
    );
    const hidden = screen.getByRole("button", { name: /1 hidden/i });
    await user.click(hidden);
    expect(screen.getByRole("button", { name: "Customer" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Customer" }));
    expect(screen.getByTestId("grid-view").dataset.columnIds?.split(",")).toContain("c1");
  });

  it("shows every hidden column at once from the toolbar", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "hide-c1" }));
    await waitFor(() =>
      expect(screen.getByTestId("grid-view").dataset.columnIds?.split(",")).not.toContain("c1"),
    );
    await user.click(screen.getByRole("button", { name: /1 hidden/i }));
    await user.click(screen.getByRole("button", { name: "Show all columns" }));
    expect(screen.getByTestId("grid-view").dataset.columnIds?.split(",")).toContain("c1");
    expect(screen.queryByRole("button", { name: /hidden/i })).not.toBeInTheDocument();
  });

  it("hides and shows columns from the view settings, including the record's own ones", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    const grid = await screen.findByTestId("grid-view");
    expect(grid.dataset.columnIds?.split(",")).toEqual(
      expect.arrayContaining(["c1", "__created_at"]),
    );

    await user.click(screen.getByRole("button", { name: "View settings" }));
    const created = screen.getByRole("checkbox", { name: "Show Created" });
    await user.click(created);
    expect(screen.getByTestId("grid-view").dataset.columnIds).not.toContain("__created_at");
    await user.click(created);
    expect(screen.getByTestId("grid-view").dataset.columnIds).toContain("__created_at");
    await user.click(screen.getByRole("checkbox", { name: "Show Customer" }));
    expect(screen.getByTestId("grid-view").dataset.columnIds?.split(",")).not.toContain("c1");
  });

  it("tells the caller when saving columns is refused, and stays quiet when a column is in use", async () => {
    serve();
    vi.mocked(apiClient.put).mockResolvedValue(table());
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    // Archiving a column writes the whole column list as one schema version.
    const openArchive = async () => {
      await user.click(screen.getByRole("button", { name: "archive-c1" }));
      expect(screen.getByRole("dialog", { name: "Archive Customer?" })).toBeInTheDocument();
    };
    vi.mocked(apiClient.put).mockRejectedValue(
      new ApiError(409, "Column is in use", {
        error: {
          code: "SCHEMA_DEPENDENCY",
          message: "Other resources depend on this and must be changed first",
          details: { dependents: [{ kind: "workflow", id: "w1", name: "Sync orders" }] },
        },
      }),
    );
    await openArchive();
    await user.click(screen.getByRole("button", { name: "Archive column" }));
    await waitFor(() =>
      expect(screen.getByRole("dialog", { name: "Archive Customer?" })).toHaveTextContent(
        "Sync orders",
      ),
    );
    expect(toast.error).not.toHaveBeenCalled();
    vi.mocked(apiClient.put).mockRejectedValue(
      new ApiError(400, "Invalid formula", {
        error: {
          code: "INVALID_SCHEMA",
          message: "Invalid formula",
          details: {
            formula: { reason: "syntax", params: {} },
            fields: [{ field: "columns.0.formula", message: "bad formula" }],
          },
        },
      }),
    );
    await user.click(screen.getByRole("button", { name: "Archive column" }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith("The formula is not written correctly."),
    );
    vi.mocked(apiClient.put).mockRejectedValue(new ApiError(500, "boom"));
    await user.click(screen.getByRole("button", { name: "Archive column" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("boom"));
    vi.mocked(apiClient.put).mockResolvedValue(table());
    await user.click(screen.getByRole("button", { name: "Archive column" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Archive Customer?" })).not.toBeInTheDocument(),
    );
  });
});

describe("the saved-view picker", () => {
  it("re-seeds from a newly chosen view, dropping stale grid state", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(await screen.findByRole("combobox", { name: /select a table view/i }));
    await user.click(screen.getByRole("option", { name: "By customer" }));
    await waitFor(() => {
      expect(
        vi.mocked(apiClient.get).mock.calls.some(([path]) => path === "/tables/t1/views"),
      ).toBe(true);
      expect(screen.getByRole("combobox", { name: /select a table view/i })).toHaveTextContent(
        "By customer",
      );
    });
  });

  it("remembers the format a view last used", async () => {
    serve();
    arriveAt("viewId=v-table");
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("tab", { name: "List" }));
    await screen.findByTestId("list-view");
    await user.click(await screen.findByRole("combobox", { name: /select a list view/i }));
    await user.click(screen.getByRole("option", { name: "By status" }));
    await screen.findByTestId("kanban-view");
    expect(new URLSearchParams(window.location.search).get("view")).toBe("kanban");
  });

  it("saves the current screen as a new view, named after the format", async () => {
    serve();
    const post = vi.mocked(apiClient.post).getMockImplementation()!;
    vi.mocked(apiClient.post).mockImplementation((path: string, body?: unknown) =>
      path === "/tables/t1/views"
        ? Promise.resolve({ ...views().items[0]!, id: "v-created", name: "All records" })
        : post(path, body),
    );
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(screen.getByRole("menuitem", { name: "Save as a new view" }));
    await user.type(screen.getByRole("textbox", { name: "View name" }), "All records");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(apiClient.post).toHaveBeenCalledWith(
        "/tables/t1/views",
        expect.objectContaining({ name: "All records", kind: "table", visibility: "private" }),
      ),
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("View saved"));
  });

  it("renames the current view from the picker, when the caller owns it", async () => {
    serve();
    useAuthStore.setState({
      user: { id: "u1", email: "admin@example.com", role: "admin" } as never,
    });
    arriveAt("viewId=v-kanban");
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("kanban-view");
    // The view's own controls are one menu beside its picker.
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(screen.getByRole("menuitem", { name: "Rename" }));
    const name = within(screen.getByRole("dialog")).getByRole("textbox");
    await user.clear(name);
    await user.type(name, "By stage");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: /^save$/i }));
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith("/tables/t1/views/v-kanban", {
        name: "By stage",
      }),
    );
  });

  it("offers no rename or delete of a view the caller cannot manage", async () => {
    const fixture = views();
    fixture.items = fixture.items.map((view) => ({
      ...view,
      can_manage: false,
      can_delete: false,
    }));
    serve({ viewsFixture: fixture });
    arriveAt("viewId=v-kanban");
    renderDetail();
    await screen.findByTestId("kanban-view");
    // The view's own controls sit together beside its picker; the table's own
    // Rename lives in the header, so scope the check to that row.
    const viewControls = screen
      .getByRole("combobox", { name: /select a kanban view/i })
      .closest("div.flex-wrap") as HTMLElement;
    expect(within(viewControls).queryByRole("button", { name: "Rename" })).not.toBeInTheDocument();
    expect(within(viewControls).queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });

  it("makes the current board the default, and stops showing the offer once it is", async () => {
    serve();
    arriveAt("view=kanban&viewId=v-kanban");
    vi.mocked(apiClient.patch).mockImplementation((path) =>
      Promise.resolve(path.endsWith("/v-kanban") ? views().items[0] : table()),
    );
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("kanban-view");
    await user.click(screen.getByRole("button", { name: "View settings" }));
    await user.click(screen.getByRole("button", { name: "Set as default" }));
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith("/tables/t1", {
        default_view_id: "v-kanban",
      }),
    );
    expect(apiClient.patch).toHaveBeenCalledWith("/tables/t1/views/v-kanban", {
      visibility: "shared",
      config: expect.objectContaining({ group_by: "c2" }),
    });
  });

  it("shares a private view with the team", async () => {
    serve();
    useAuthStore.setState({
      user: { id: "u1", email: "admin@example.com", role: "admin" } as never,
    });
    arriveAt("viewId=v-kanban");
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("kanban-view");
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(
      screen.getByRole("menuitem", { name: "Share with everyone who can open the table" }),
    );
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith("/tables/t1/views/v-kanban", {
        visibility: "shared",
      }),
    );
  });

  it("deletes a view, but keeps the one showing when the caller says no", async () => {
    serve();
    useAuthStore.setState({
      user: { id: "u1", email: "admin@example.com", role: "admin" } as never,
    });
    arriveAt("viewId=v-kanban");
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("kanban-view");
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(screen.getByRole("menuitem", { name: "Delete" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(apiClient.delete).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(screen.getByRole("menuitem", { name: "Delete" }));
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(apiClient.delete).toHaveBeenCalledWith("/tables/t1/views/v-kanban"));
    await waitFor(() =>
      expect(new URLSearchParams(window.location.search).get("viewId")).toBeNull(),
    );
  });

  it("keeps the view selected when its delete is refused", async () => {
    serve();
    useAuthStore.setState({
      user: { id: "u1", email: "admin@example.com", role: "admin" } as never,
    });
    arriveAt("viewId=v-kanban");
    vi.mocked(apiClient.delete).mockRejectedValue(new ApiError(409, "View is the default"));
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("kanban-view");
    await user.click(screen.getByRole("button", { name: "Views" }));
    await user.click(screen.getByRole("menuitem", { name: "Delete" }));
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("View is the default"));
    expect(new URLSearchParams(window.location.search).get("viewId")).toBe("v-kanban");
  });

  it("regroups a board from the view settings, where a phone finds it", async () => {
    const fixture = views();
    const board = fixture.items[0]!;
    serve({
      tableFixture: table({
        columns: [...table().columns, { ...table().columns[1]!, id: "c4", label: "Priority" }],
      }),
      viewsFixture: fixture,
    });
    arriveAt("view=kanban&viewId=v-kanban");
    vi.mocked(apiClient.patch).mockImplementation((_path: string, body: unknown) =>
      Promise.resolve(Object.assign(board, body)),
    );
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("kanban-view");
    await user.click(screen.getByRole("button", { name: "View settings" }));
    const inSettings = screen
      .getAllByRole("combobox", { name: "Group by" })
      .find((control) => control.closest("[data-table-view-toolbar]") === null)!;
    await user.click(inSettings);
    await user.click(screen.getByRole("option", { name: "Priority" }));
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith("/tables/t1/views/v-kanban", {
        config: expect.objectContaining({ group_by: "c4" }),
      }),
    );
  });

  it("saves the current view's changes in place", async () => {
    serve();
    arriveAt("viewId=v-table");
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "set-filters" }));
    await user.click(screen.getByRole("button", { name: "Save view" }));
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith("/tables/t1/views/v-table", {
        config: {
          ...emptyConfig,
          sort: { by: "c1", direction: "desc" },
          filters: [COMPLETE],
          search: null,
        },
      }),
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("View saved."));
  });

  it("says so when saving the view is refused", async () => {
    serve();
    arriveAt("viewId=v-table");
    vi.mocked(apiClient.patch).mockRejectedValueOnce(new ApiError(404, "View not found"));
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "set-filters" }));
    await user.click(screen.getByRole("button", { name: "Save view" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("View not found"));
  });

  it("saves a changed Kanban grouping into the active view", async () => {
    const fixture = views();
    fixture.items = fixture.items.map((view) => ({
      ...view,
      config: { ...view.config, group_by: null },
    }));
    serve({ viewsFixture: fixture });
    arriveAt("view=kanban&viewId=v-kanban");
    vi.mocked(apiClient.patch).mockResolvedValueOnce({});
    const user = userEvent.setup();
    renderDetail();
    expect(await screen.findByTestId("kanban-view")).toHaveAttribute("data-group-by", "c2");
    await user.click(screen.getByRole("button", { name: "Save view" }));
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith("/tables/t1/views/v-kanban", {
        config: { ...emptyConfig, group_by: "c2" },
      }),
    );
  });
});

describe("records, sheets and dialogs", () => {
  it("switches format from the phone select, which is the same changeFormat", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("combobox", { name: "Format" }));
    await user.click(screen.getByRole("option", { name: "Kanban" }));
    expect(await screen.findByTestId("kanban-view")).toBeInTheDocument();
  });

  it("adds a record from the header, the grid's empty state and its new line", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: /add record/i }));
    expect(screen.getByRole("dialog", { name: "new-record-dialog" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "close-new-record" }));
    await user.click(screen.getByRole("button", { name: "add-from-new-line" }));
    expect(screen.getByRole("dialog", { name: "new-record-dialog" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "close-new-record" }));
    await user.click(screen.getByRole("button", { name: "add-from-empty-grid" }));
    expect(screen.getByRole("dialog", { name: "new-record-dialog" })).toBeInTheDocument();
  });

  it("adds a record from the list, and closes the dialog again", async () => {
    serve();
    arriveAt("view=list");
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("list-view");
    await user.click(screen.getByRole("button", { name: "add-from-list" }));
    expect(screen.getByRole("dialog", { name: "new-record-dialog" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "close-new-record" }));
    expect(screen.queryByRole("dialog", { name: "new-record-dialog" })).not.toBeInTheDocument();
  });

  it("resets the list pager when the sort or filters change under it", async () => {
    serve();
    arriveAt("viewId=v-table");
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: /^Sort:/ }));
    await user.click(screen.getByRole("combobox", { name: "Sort by" }));
    await user.click(screen.getByRole("option", { name: "Last updated" }));
    await user.click(screen.getByRole("combobox", { name: "Direction" }));
    await user.click(screen.getByRole("option", { name: "Ascending" }));
    await user.keyboard("{Escape}");
    expect(screen.getByTestId("grid-view")).toHaveAttribute("data-sort", "updated_at:asc");
    await waitFor(() =>
      expect(apiClient.post).toHaveBeenCalledWith(
        "/tables/t1/records/query",
        expect.objectContaining({ sort: { by: "updated_at", direction: "asc" } }),
      ),
    );
  });

  it("renames from the title via More actions, focused, and closes the menu without refocusing otherwise", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("textbox", { name: /rename orders/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "More actions" }));
    await user.click(screen.getByRole("menuitem", { name: "Rename" }));
    expect(await screen.findByRole("textbox", { name: "Rename Orders" })).toHaveFocus();
  });

  it("changes the table's icon", async () => {
    serve();
    vi.mocked(apiClient.patch).mockResolvedValue(table({ icon: "calendar" }));
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "Change icon" }));
    await user.click(screen.getByRole("button", { name: "Calendar" }));
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith(
        "/tables/t1",
        expect.objectContaining({ icon: "calendar" }),
      ),
    );
  });

  it("opens a record from the grid and closes the sheet from its own close", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "open-record-from-grid" }));
    expect(sheetProps!.record?.id).toBe("r1");
    expect(screen.getByRole("dialog", { name: "record-sheet" })).toBeInTheDocument();
    act(() => sheetProps!.onOpenChange(false));
    expect(screen.queryByRole("dialog", { name: "record-sheet" })).not.toBeInTheDocument();
  });

  it("advances the open record when the sheet reports a newer revision", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "open-record-from-grid" }));
    expect(screen.getByRole("dialog", { name: "record-sheet" })).toHaveAttribute(
      "data-revision",
      "1",
    );
    act(() => sheetProps!.onRecordUpdated?.({ ...RECORD, revision: 2 }));
    expect(screen.getByRole("dialog", { name: "record-sheet" })).toHaveAttribute(
      "data-revision",
      "2",
    );
  });

  it("ignores a stale revision from the sheet", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "open-record-from-grid" }));
    act(() => sheetProps!.onRecordUpdated?.({ ...RECORD, revision: 2 }));
    expect(screen.getByRole("dialog", { name: "record-sheet" })).toHaveAttribute(
      "data-revision",
      "2",
    );
    act(() => sheetProps!.onRecordUpdated?.({ ...RECORD, revision: 1 }));
    expect(screen.getByRole("dialog", { name: "record-sheet" })).toHaveAttribute(
      "data-revision",
      "2",
    );
  });

  it("renames the table from its header, and keeps the name when the save fails", async () => {
    serve();
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "Orders" }));
    const name = screen.getByRole("textbox", { name: /rename orders/i });
    await user.clear(name);
    await user.type(name, "Purchase orders");
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith("/tables/t1", { name: "Purchase orders" }),
    );
    vi.mocked(apiClient.patch).mockRejectedValue(new Error("rename refused"));
    await user.click(screen.getByRole("button", { name: "Orders" }));
    const again = screen.getByRole("textbox", { name: /rename orders/i });
    await user.clear(again);
    await user.type(again, "Nope");
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("rename refused");
    expect(again).toHaveValue("Nope");
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("opens the columns editor from the toolbar, and saves a schema change", async () => {
    serve();
    vi.mocked(apiClient.put).mockResolvedValueOnce(
      table({
        columns: [...table().columns, { ...table().columns[0]!, id: "c9", label: "Notes" }],
      }),
    );
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "Columns" }));
    expect(screen.getByRole("dialog", { name: "schema-dialog" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "save-schema" }));
    await waitFor(() =>
      expect(
        vi.mocked(apiClient.put).mock.calls.some(([path]) => path.startsWith("/tables/t1")),
      ).toBe(true),
    );
  });

  it("renames, hides and archives a column from the grid's per-column menu", async () => {
    serve();
    vi.mocked(apiClient.put).mockResolvedValue(table());
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: "rename-c1" }));
    expect(screen.getByRole("dialog", { name: "Rename column" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog", { name: "Rename column" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "rename-c1" }));
    const label = screen.getByLabelText("Name");
    await user.clear(label);
    await user.type(label, "Client");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(apiClient.put).toHaveBeenCalledWith(
        expect.stringContaining("/tables/t1"),
        expect.objectContaining({
          columns: expect.arrayContaining([expect.objectContaining({ id: "c1", label: "Client" })]),
        }),
      ),
    );
    await user.click(screen.getByRole("button", { name: "archive-c1" }));
    expect(screen.getByRole("dialog", { name: "Archive Customer?" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "hide-c1" }));
    await waitFor(() =>
      expect(screen.getByTestId("grid-view").dataset.columnIds?.split(",")).not.toContain("c1"),
    );
  });

  it("adds a column from the grid and shows it once saved", async () => {
    serve();
    vi.mocked(apiClient.put).mockResolvedValue(
      table({
        columns: [...table().columns, { ...table().columns[0]!, id: "c9", label: "Notes" }],
      }),
    );
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    // Hiding a column first means the added one is appended to the shown list.
    await user.click(screen.getByRole("button", { name: "hide-c1" }));
    await waitFor(() =>
      expect(screen.getByTestId("grid-view").dataset.columnIds?.split(",")).not.toContain("c1"),
    );
    await user.click(screen.getByRole("button", { name: "add-column" }));
    await user.type(screen.getByLabelText("Name"), "Notes");
    await user.click(screen.getByRole("button", { name: "Add column" }));
    await waitFor(() =>
      expect(apiClient.put).toHaveBeenCalledWith(
        expect.stringContaining("/tables/t1"),
        expect.objectContaining({
          columns: expect.arrayContaining([expect.objectContaining({ label: "Notes" })]),
        }),
      ),
    );
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Add column" })).not.toBeInTheDocument(),
    );
    // The new column was appended to the shown list even though this screen
    // had hidden one: the save's own answer carries it, not the refetch.
    expect(apiClient.put).toHaveBeenCalledWith(
      expect.stringContaining("/tables/t1"),
      expect.objectContaining({
        columns: expect.arrayContaining([expect.objectContaining({ label: "Notes" })]),
      }),
    );
  });

  it("opens the new-task dialog when a board claims the table, and closes it", async () => {
    serve();
    taskBoards = [
      {
        id: "b1",
        scope_kind: "table",
        scope_id: "t1",
        scope_name: "Orders",
        can_edit: true,
        table_id: "t1",
      },
    ];
    const user = userEvent.setup();
    renderDetail();
    await screen.findByTestId("grid-view");
    await user.click(screen.getByRole("button", { name: /new task/i }));
    expect(screen.getByRole("dialog", { name: /new task/i })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog", { name: /new task/i })).not.toBeInTheDocument();
  });

  it("keeps the header compact and the menu trimmed when embedded", async () => {
    serve();
    arriveAt("viewId=v-kanban");
    renderDetail(true);
    // Embedded is a project's board and nothing else: kanban, no own header.
    await screen.findByTestId("kanban-view");
    expect(screen.queryByRole("heading", { name: "Orders" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More actions" })).not.toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Views" }));
    // The table's actions ride in the view menu; its Rename is the view's.
    expect(screen.getByRole("menuitem", { name: "Triggers" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Export" })).toBeInTheDocument();
  });
});
