"use client";

import { useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { PageHeader } from "@/components/dashboard/page-header";
import { CatalogLoading } from "@/components/states/catalog-loading";
import { ErrorState } from "@/components/states";
import { Badge, Button, Card, CardContent, CardHeader, CardTitle, Checkbox } from "@/components/ui";
import { useModelProfiles } from "@/hooks/use-model-providers";
import { getErrorMessage } from "@/lib/api-error";
import { ROUTES } from "@/lib/constants";
import { marketplaceApi } from "@/lib/marketplace-api";
import type { CatalogEntry, InstallReceipt } from "@/types/marketplace";

export default function MarketplacePage() {
  const t = useTranslations("marketplace");
  const tErrors = useTranslations("errors");
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<CatalogEntry | null>(null);
  const [modelId, setModelId] = useState("");
  const [includeSeed, setIncludeSeed] = useState(false);
  const [receipt, setReceipt] = useState<InstallReceipt | null>(null);
  const { profiles } = useModelProfiles();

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
      <PageHeader title={t("title")} />
      {catalog.isLoading ? (
        <CatalogLoading />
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
                    {entry.installed ? <Badge>{t("installed")}</Badge> : null}
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-3">
                  <p className="text-sm text-muted-foreground">{entry.summary}</p>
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
                    <CatalogLoading />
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
