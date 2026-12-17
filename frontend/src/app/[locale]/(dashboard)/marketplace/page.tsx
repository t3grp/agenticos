"use client";

import { useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { PageHeader } from "@/components/dashboard/page-header";
import { CatalogLoading } from "@/components/states/catalog-loading";
import { ErrorState } from "@/components/states";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Checkbox,
  Input,
} from "@/components/ui";
import { useArtifacts } from "@/hooks/use-artifacts";
import { useModelProfiles } from "@/hooks/use-model-providers";
import { getErrorMessage } from "@/lib/api-error";
import { ROUTES } from "@/lib/constants";
import { marketplaceApi } from "@/lib/marketplace-api";
import type { CatalogEntry, ExportPreview, InstallReceipt } from "@/types/marketplace";

export default function MarketplacePage() {
  const t = useTranslations("marketplace");
  const tErrors = useTranslations("errors");
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<CatalogEntry | null>(null);
  const [modelId, setModelId] = useState("");
  const [includeSeed, setIncludeSeed] = useState(false);
  const [receipt, setReceipt] = useState<InstallReceipt | null>(null);
  const { profiles } = useModelProfiles();
  const { artifacts } = useArtifacts();
  const [publishOpen, setPublishOpen] = useState(false);
  const [publishForm, setPublishForm] = useState({
    artifactId: "",
    package_id: "",
    version: "1.0.0",
    publisher_name: "T3",
    summary: "",
    category: "general",
    license: "proprietary",
    attribution: "",
    attested: false,
  });
  const [preview, setPreview] = useState<ExportPreview | null>(null);
  const listings = useQuery({
    queryKey: ["marketplace", "listings"],
    queryFn: marketplaceApi.listings,
    enabled: publishOpen,
    retry: false,
  });
  const publishBody = () => {
    const { artifactId: _artifactId, ...body } = publishForm;
    return body;
  };
  const previewPublish = useMutation({
    mutationFn: () => marketplaceApi.previewPublish(publishForm.artifactId, publishBody()),
    onSuccess: setPreview,
    onError: (error) => toast.error(getErrorMessage(error, tErrors)),
  });
  const [takeNew, setTakeNew] = useState<Record<string, boolean>>({});
  const [confirmDestructive, setConfirmDestructive] = useState(false);
  const updatePlan = useQuery({
    queryKey: ["marketplace", "update-plan", selected?.id],
    queryFn: () => marketplaceApi.updatePlan(selected!.id),
    enabled: selected?.update_available === true,
    retry: false,
  });
  const update = useMutation({
    mutationFn: () =>
      marketplaceApi.update(selected!.id, {
        fingerprint: updatePlan.data!.fingerprint,
        apply: Object.entries(takeNew)
          .filter(([, take]) => take)
          .map(([key]) => key),
        confirm_destructive: confirmDestructive,
        model_profile_ids: modelId
          ? Object.fromEntries(
              (plan.data?.requirements.models ?? []).map((model) => [model.key, modelId]),
            )
          : {},
      }),
    onSuccess: () => {
      toast.success(t("updated"));
      queryClient.invalidateQueries({ queryKey: ["marketplace"] });
    },
    onError: (error) => toast.error(getErrorMessage(error, tErrors)),
  });
  const [confirmRows, setConfirmRows] = useState(false);
  const setState = useMutation({
    mutationFn: (input: {
      packageId: string;
      version: string;
      action: "unpublish" | "relist" | "revoke";
    }) => marketplaceApi.setListingState(input.packageId, input.version, input.action, ""),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["marketplace"] }),
    onError: (error) => toast.error(getErrorMessage(error, tErrors)),
  });
  const uninstall = useMutation({
    mutationFn: () => marketplaceApi.uninstall(selected!.id, confirmRows),
    onSuccess: (result) => {
      toast.success(t("uninstalled"));
      for (const note of result.notes) toast(note);
      queryClient.invalidateQueries({ queryKey: ["marketplace"] });
    },
    onError: (error) => toast.error(getErrorMessage(error, tErrors)),
  });
  const publish = useMutation({
    mutationFn: () => marketplaceApi.publish(publishForm.artifactId, publishBody()),
    onSuccess: () => {
      toast.success(t("published"));
      setPreview(null);
      queryClient.invalidateQueries({ queryKey: ["marketplace"] });
    },
    onError: (error) => toast.error(getErrorMessage(error, tErrors)),
  });

  const catalog = useQuery({
    queryKey: ["marketplace", "packages"],
    queryFn: marketplaceApi.list,
  });
  const plan = useQuery({
    queryKey: ["marketplace", "plan", selected?.id],
    queryFn: () => marketplaceApi.plan(selected!.id),
    enabled: selected !== null,
  });
  const install = useMutation({
    mutationFn: () => {
      const models: Record<string, string> = {};
      for (const model of plan.data?.requirements.models ?? []) {
        if (modelId) models[model.key] = modelId;
      }
      return marketplaceApi.install(selected!.id, {
        fingerprint: plan.data!.fingerprint,
        model_profile_ids: models,
        include_seed: includeSeed,
      });
    },
    onSuccess: (result) => {
      setReceipt(result);
      toast.success(t("installed"));
      queryClient.invalidateQueries({ queryKey: ["marketplace"] });
    },
    onError: (error) => toast.error(getErrorMessage(error, tErrors)),
  });

  return (
    <div className="mx-auto w-full max-w-6xl space-y-6 p-6">
      <div className="flex items-center justify-between gap-4">
        <PageHeader title={t("title")} />
        <Button variant="outline" onClick={() => setPublishOpen((open) => !open)}>
          {t("publish")}
        </Button>
      </div>
      {publishOpen ? (
        <Card>
          <CardHeader>
            <CardTitle>{t("publishApp")}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <label className="block space-y-2 text-sm">
                <span className="font-semibold">{t("app")}</span>
                <select
                  className="w-full rounded-md border bg-transparent p-2"
                  value={publishForm.artifactId}
                  onChange={(event) =>
                    setPublishForm({ ...publishForm, artifactId: event.target.value })
                  }
                >
                  <option value="">{t("app")}</option>
                  {artifacts.map((artifact) => (
                    <option key={artifact.id} value={artifact.id}>
                      {artifact.title}
                    </option>
                  ))}
                </select>
              </label>
              {(
                [
                  ["package_id", "packageId"],
                  ["version", "version"],
                  ["publisher_name", "publisher"],
                  ["summary", "summary"],
                  ["category", "category"],
                  ["license", "license"],
                  ["attribution", "attribution"],
                ] as const
              ).map(([field, label]) => (
                <label key={field} className="block space-y-2 text-sm">
                  <span className="font-semibold">{t(label)}</span>
                  <Input
                    value={publishForm[field]}
                    onChange={(event) =>
                      setPublishForm({ ...publishForm, [field]: event.target.value })
                    }
                  />
                </label>
              ))}
            </div>
            <label className="flex items-center gap-2 text-sm">
              <Checkbox
                checked={publishForm.attested}
                onCheckedChange={(value) =>
                  setPublishForm({ ...publishForm, attested: value === true })
                }
              />
              {t("attest")}
            </label>
            <div className="flex gap-2">
              <Button
                variant="outline"
                disabled={!publishForm.artifactId || previewPublish.isPending}
                onClick={() => previewPublish.mutate()}
              >
                {t("preview")}
              </Button>
              <Button
                disabled={
                  !publishForm.artifactId ||
                  !publishForm.attested ||
                  publish.isPending ||
                  (preview !== null && preview.secret_findings.length > 0)
                }
                onClick={() => publish.mutate()}
              >
                {t("publish")}
              </Button>
            </div>
            {preview ? (
              <div className="space-y-2 text-sm">
                <p>
                  {t("resources")}: {preview.resources.join(", ")}
                </p>
                {preview.external_urls.length > 0 ? (
                  <p>
                    {t("externalUrls")}: {preview.external_urls.join(", ")}
                  </p>
                ) : null}
                {preview.secret_findings.map((finding) => (
                  <p key={finding}>
                    {t("findings")}: {finding}
                  </p>
                ))}
              </div>
            ) : null}
            {(listings.data ?? []).length > 0 ? (
              <div className="space-y-2 text-sm">
                <h3 className="font-semibold">{t("listings")}</h3>
                <ul className="space-y-1">
                  {(listings.data ?? []).map((listing) => (
                    <li
                      key={`${listing.package_id}@${listing.version}`}
                      className="flex flex-wrap items-center gap-2"
                    >
                      <span>
                        {listing.name} · {listing.version} · {t("state")}: {listing.state}
                        {listing.state_reason ? ` · ${listing.state_reason}` : ""}
                      </span>
                      {listing.state === "listed" ? (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() =>
                            setState.mutate({
                              packageId: listing.package_id,
                              version: listing.version,
                              action: "unpublish",
                            })
                          }
                        >
                          {t("unpublish")}
                        </Button>
                      ) : null}
                      {listing.state === "unlisted" ? (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() =>
                            setState.mutate({
                              packageId: listing.package_id,
                              version: listing.version,
                              action: "relist",
                            })
                          }
                        >
                          {t("relist")}
                        </Button>
                      ) : null}
                      {listing.state !== "revoked" ? (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() =>
                            setState.mutate({
                              packageId: listing.package_id,
                              version: listing.version,
                              action: "revoke",
                            })
                          }
                        >
                          {t("revoke")}
                        </Button>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </CardContent>
        </Card>
      ) : null}
      {catalog.isLoading ? (
        <CatalogLoading kind="resource" />
      ) : catalog.isError ? (
        <ErrorState />
      ) : (
        <div className="grid gap-6 lg:grid-cols-[1fr_420px]">
          <div className="grid content-start gap-4 sm:grid-cols-2">
            {(catalog.data ?? []).map((entry) => (
              <Card key={entry.id}>
                <CardHeader>
                  <CardTitle className="flex items-center justify-between gap-2">
                    {entry.name}
                    {entry.update_available ? (
                      <Badge>{t("update")}</Badge>
                    ) : entry.installed ? (
                      <Badge>{t("installed")}</Badge>
                    ) : null}
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-3">
                  <p className="text-muted-foreground text-sm">{entry.summary}</p>
                  <p className="text-sm">
                    {entry.publisher} · {entry.version} · {entry.category}
                  </p>
                  <Button
                    variant={selected?.id === entry.id ? "default" : "outline"}
                    onClick={() => {
                      setSelected(entry);
                      setReceipt(null);
                    }}
                  >
                    {t("view")}
                  </Button>
                </CardContent>
              </Card>
            ))}
          </div>
          <div>
            {selected ? (
              <Card>
                <CardHeader>
                  <CardTitle>{selected.name}</CardTitle>
                </CardHeader>
                <CardContent className="space-y-4">
                  {plan.isLoading ? (
                    <CatalogLoading kind="resource" />
                  ) : plan.data ? (
                    <>
                      <section>
                        <h3 className="font-semibold">{t("creates")}</h3>
                        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
                          {plan.data.created.map((item) => (
                            <li key={item}>{item}</li>
                          ))}
                        </ul>
                      </section>
                      {selected.state !== "listed" ? (
                        <p className="text-sm">
                          {t("state")}: {selected.state}
                          {selected.state_reason ? ` · ${selected.state_reason}` : ""}
                        </p>
                      ) : null}
                      {selected.installed ? (
                        <div className="space-y-2">
                          <label className="flex items-center gap-2 text-sm">
                            <Checkbox
                              checked={confirmRows}
                              onCheckedChange={(value) => setConfirmRows(value === true)}
                            />
                            {t("confirmRows")}
                          </label>
                          <Button
                            variant="outline"
                            disabled={uninstall.isPending}
                            onClick={() => uninstall.mutate()}
                          >
                            {t("uninstall")}
                          </Button>
                        </div>
                      ) : null}
                      {plan.data.requirements.models.map((model) => (
                        <label key={model.key} className="block space-y-2 text-sm">
                          <span className="font-semibold">{model.label}</span>
                          <select
                            className="w-full rounded-md border bg-transparent p-2"
                            value={modelId}
                            onChange={(event) => setModelId(event.target.value)}
                          >
                            <option value="">{t("selectModel")}</option>
                            {profiles.map((profile) => (
                              <option key={profile.id} value={profile.id}>
                                {profile.label} · {profile.model}
                              </option>
                            ))}
                          </select>
                        </label>
                      ))}
                      {plan.data.requirements.connections.map((connection) => (
                        <p key={connection.key} className="text-sm">
                          {t("connection")}: {connection.catalog_key}
                        </p>
                      ))}
                      {plan.data.requirements.secrets.map((secret) => (
                        <p key={secret.key} className="text-sm">
                          {t("secret")}: {secret.label}
                        </p>
                      ))}
                      {plan.data.seed_rows > 0 ? (
                        <label className="flex items-center gap-2 text-sm">
                          <Checkbox
                            checked={includeSeed}
                            onCheckedChange={(value) => setIncludeSeed(value === true)}
                          />
                          {t("seedRows", { count: plan.data.seed_rows })}
                        </label>
                      ) : null}
                      {selected.update_available && updatePlan.isPending ? (
                        <p className="text-sm">{t("updatePlanLoading")}</p>
                      ) : null}
                      {selected.update_available && updatePlan.isError ? (
                        <div className="space-y-2">
                          <p className="text-sm">
                            {t("updatePlanError")}: {getErrorMessage(updatePlan.error, tErrors)}
                          </p>
                          <Button variant="outline" onClick={() => updatePlan.refetch()}>
                            {t("retry")}
                          </Button>
                        </div>
                      ) : null}
                      {selected.update_available && updatePlan.data ? (
                        <section className="space-y-3">
                          <h3 className="font-semibold">
                            {t("updateAvailable", {
                              from: updatePlan.data.installed_version,
                              to: updatePlan.data.target_version,
                            })}
                          </h3>
                          <ul className="space-y-2 text-sm">
                            {updatePlan.data.resources
                              .filter((resource) => resource.change !== "unchanged")
                              .map((resource) => (
                                <li key={resource.key} className="space-y-1">
                                  <span>
                                    {resource.key} · {resource.change}
                                    {resource.edited ? ` · ${t("edited")}` : ""}
                                  </span>
                                  {resource.details.map((detail) => (
                                    <span key={detail} className="text-muted-foreground block">
                                      {detail}
                                    </span>
                                  ))}
                                  {resource.edited && resource.change === "changed" ? (
                                    <label className="flex items-center gap-2">
                                      <Checkbox
                                        checked={takeNew[resource.key] === true}
                                        onCheckedChange={(value) =>
                                          setTakeNew({
                                            ...takeNew,
                                            [resource.key]: value === true,
                                          })
                                        }
                                      />
                                      {takeNew[resource.key] ? t("takeNew") : t("keepMine")}
                                    </label>
                                  ) : null}
                                </li>
                              ))}
                          </ul>
                          {updatePlan.data.requirement_changes.map((change) => (
                            <p key={change} className="text-sm">
                              {change}
                            </p>
                          ))}
                          {updatePlan.data.resources.some((resource) => resource.destructive) ? (
                            <label className="flex items-center gap-2 text-sm">
                              <Checkbox
                                checked={confirmDestructive}
                                onCheckedChange={(value) => setConfirmDestructive(value === true)}
                              />
                              {t("confirmDestructive")}
                            </label>
                          ) : null}
                          <Button disabled={update.isPending} onClick={() => update.mutate()}>
                            {t("applyUpdate")}
                          </Button>
                        </section>
                      ) : null}
                      <Button
                        disabled={
                          install.isPending ||
                          (plan.data.requirements.models.length > 0 && !modelId)
                        }
                        onClick={() => install.mutate()}
                      >
                        {t("install")}
                      </Button>
                      {receipt ? (
                        <div className="space-y-2 text-sm">
                          <p>{t("installed")}</p>
                          <ul className="list-disc pl-5">
                            {receipt.resources.map((resource) => (
                              <li key={resource.key}>{resource.name}</li>
                            ))}
                          </ul>
                          {receipt.notes.map((note) => (
                            <p key={note}>{note}</p>
                          ))}
                          {receipt.app_id ? (
                            <Button asChild>
                              <Link href={ROUTES.ARTIFACT_DETAIL(receipt.app_id)}>
                                {t("openApp")}
                              </Link>
                            </Button>
                          ) : null}
                        </div>
                      ) : null}
                    </>
                  ) : (
                    <ErrorState />
                  )}
                </CardContent>
              </Card>
            ) : null}
          </div>
        </div>
      )}
    </div>
  );
}
