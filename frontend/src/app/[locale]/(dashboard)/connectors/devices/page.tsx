"use client";

import { useTranslations } from "next-intl";

import { PageHeader } from "@/components/dashboard/page-header";
import { NetworkDevicesTabs } from "@/components/connections/network-devices-tabs";

export default function DevicesAndNetworksPage() {
  const t = useTranslations("networkConnections");
  return (
    <div className="flex flex-1 flex-col space-y-4">
      <PageHeader title={t("pageTitle")} description={t("pageDescription")} />
      <NetworkDevicesTabs />
    </div>
  );
}
