import { SettingsWorkspace } from "@/components/settings/settings-workspace";
import type { SettingsGroupId } from "@/lib/api/types/admin";

export const instant = false;

export default async function Page({ params }: { params: Promise<{ group: string }> }) {
  const { group } = await params;
  return <SettingsWorkspace group={group as SettingsGroupId} />;
}
