import { RolePage } from "@/components/admin/roles";

export const instant = false;

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <RolePage code={id} />;
}
