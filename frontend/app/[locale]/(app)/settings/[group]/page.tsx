import { isSettingsGroupId, SettingsWorkspace } from "@/components/settings/settings-workspace";
import { EmptyState } from "@/components/feedback/states";
import type { SettingsGroupId } from "@/lib/api/types/admin";

export const instant = false;

export default async function Page({ params }: { params: Promise<{ group: string }> }) {
  const { group } = await params;
  if (!isSettingsGroupId(group)) {
    return <EmptyState title={group} />;
  }
  return <SettingsWorkspace group={group as SettingsGroupId} />;
}
