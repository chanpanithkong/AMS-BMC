import { expect, test } from "@playwright/test";
import { expectNoSeriousA11yIssues, navTo, pickSelect, signInAs, switchUser } from "./helpers";

// Phase 7 end-to-end tests: SCR-16 Users & 3-View RBAC Matrix, SCR-18 Audit Trail,
// SCR-19 System Settings (AT-CFG-01, AT-CFG-02), /profile/* self-service, Khmer i18n,
// WCAG 2.2 AA axe checks, and @responsive checks at 1280 px and 390 px.

test.describe("administration, audit trail and settings (Phase 7)", () => {
  test("SYSADMIN manages users, uses 3-view RBAC matrix, and OWNER approves sensitive role change", async ({ page }) => {
    await signInAs(page, "sysadmin");

    // Navigate to User Management -> Users via sidebar (client-side).
    await navTo(page, "User Management", "Users");
    await expect(page.getByRole("heading", { name: "Users" })).toBeVisible();
    await expect(page.getByTestId("new-user")).toBeVisible();

    // Opening own account enforces self-permission restriction.
    await page.getByRole("link", { name: "sysadmin" }).click();
    await expect(page.getByTestId("user-page")).toBeVisible();
    await expect(page.getByText(/cannot modify your own roles, permissions/)).toBeVisible();
    await expect(page.getByTestId("access-save")).toHaveCount(0);

    // Navigate to Roles & 3-View RBAC Matrix.
    await navTo(page, "User Management", "Roles and Permissions");
    await expect(page.getByTestId("roles-table")).toBeVisible();

    // Switch to View 2: Cross-Role Matrix Grid and View 3: Inline Role Editor, then back to Directory.
    await page.getByTestId("rbac-tab-matrix").click();
    await expect(page.getByTestId("rbac-cross-matrix")).toBeVisible();
    await page.getByTestId("rbac-tab-editor").click();
    await expect(page.getByTestId("rbac-inline-editor")).toBeVisible();
    await page.getByTestId("rbac-tab-directory").click();
    await expect(page.getByTestId("new-role-form")).toBeVisible();

    // Create a custom role copied from READONLY.
    await pickSelect(page, page.locator("#role-copy"), "READONLY");
    await page.locator("#role-code").fill("SR_AUDITOR");
    await page.locator("#role-name").fill("Senior Auditor");
    await page.getByRole("button", { name: "Create role" }).click();
    await expect(page.getByTestId("role-page")).toBeVisible();
    await expect(page.getByRole("heading", { name: /SR_AUDITOR/ })).toBeVisible();

    // Adding a sensitive permission (gl.journal.approve) queues Owner approval (FR-RBAC-010).
    await page.getByTestId("perm-gl.journal.approve").click();
    await page.getByTestId("role-save").click();
    await expect(page.getByTestId("role-pending")).toBeVisible();

    // Switch to OWNER (?next= returns straight to /en/admin/roles/SR_AUDITOR) and approve.
    await switchUser(page, "owner");
    await expect(page.getByTestId("role-pending")).toBeVisible();
    await page.getByTestId("role-approve").click();
    await page.getByTestId("confirm-action").click();
    await expect(page.getByTestId("role-pending")).toHaveCount(0);
  });

  test("AUDITOR verifies audit hash-chain integrity, inspects event detail and exports CSV (SCR-18)", async ({ page }) => {
    await signInAs(page, "auditor");
    await navTo(page, "Audit Trail");
    const integrity = page.getByTestId("audit-integrity");
    await expect(integrity).toBeVisible();
    await expect(integrity).toHaveAttribute("data-ok", "true");

    // Click the first audit event row to inspect the hash-chain detail drawer.
    await page.locator("tbody tr").first().click();
    await expect(page.getByTestId("audit-detail")).toBeVisible();
    await expect(page.getByText(/Previous SHA-256:/)).toBeVisible();
    await page.keyboard.press("Escape");

    // Export CSV (also records audit-logs.export).
    const downloadPromise = page.waitForEvent("download");
    await page.getByTestId("audit-export").click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toBe("audit-trail.csv");
  });

  test("FINMGR hits CURRENCY_IN_USE on KHR (AT-CFG-02) and OWNER approves critical company setting (AT-CFG-01)", async ({ page }) => {
    const visible = (id: string) => page.getByTestId(id).filter({ visible: true });
    await signInAs(page, "finmgr");
    await navTo(page, "System Settings", "Currencies");
    await expect(visible("settings-workspace")).toHaveAttribute("data-group", "currencies");

    // Uncheck KHR active (row 2; USD checkbox is disabled) -> CURRENCY_IN_USE.
    const khrRow = visible("settings-workspace").locator("tbody tr").filter({ has: page.locator('input[value="KHR"]') });
    await khrRow.getByRole("checkbox").click();
    await visible("settings-save").click();
    await expect(visible("settings-error")).toContainText("posted transactions and cannot be removed");

    // Navigate via settings rail to Company and toggle Reduced segregation-of-duties mode (critical field).
    await visible("settings-nav-company").click();
    await expect(visible("settings-workspace")).toHaveAttribute("data-group", "company");
    await visible("settings-workspace").getByRole("switch", { name: "Reduced segregation-of-duties mode" }).click();

    // Reason is required for critical settings changes.
    await visible("settings-save").click();
    await expect(visible("settings-error")).toContainText("reason is required");

    await visible("settings-reason").fill("Small branch holiday coverage");
    await visible("settings-save").click();
    await expect(visible("settings-pending")).toBeVisible();

    // Switch to OWNER and approve the pending critical configuration change.
    await switchUser(page, "owner");
    await expect(visible("settings-pending")).toBeVisible();
    await visible("settings-approve").click();
    await page.getByTestId("confirm-action").click();
    await expect(visible("settings-pending")).toHaveCount(0);

    // Check Backup Status panel shows healthy automated PostgreSQL backup (OWNER has cfg.view, not cfg.manage).
    await visible("settings-nav-backup-status").click();
    await expect(visible("settings-workspace")).toContainText("Automated daily pg_dump backup pipeline active");
    await expect(visible("backup-export")).toHaveCount(0);
  });

  test("self-service profile, password and MFA setup work", async ({ page }) => {
    await signInAs(page, "acct");
    await page.goto("/en/profile");
    await expect(page.getByTestId("profile-page")).toBeVisible();
    await page.getByRole("link", { name: "Change Password" }).click();
    await expect(page.getByTestId("profile-password-page")).toBeVisible();
    await page.getByRole("link", { name: "Two-Step Verification" }).click();
    await expect(page.getByTestId("profile-mfa-page")).toBeVisible();
    await page.getByTestId("mfa-start").click();
    await expect(page.locator('img[src^="data:image/svg+xml"]')).toBeVisible();
  });

  test("admin, audit trail and settings screens render in Khmer", async ({ page }) => {
    await signInAs(page, "owner", "km");
    await page.goto("/km/admin/roles");
    await expect(page.getByTestId("roles-table")).toBeVisible();
    await page.goto("/km/audit-trail");
    await expect(page.getByTestId("audit-integrity")).toBeVisible();
    await page.goto("/km/settings/company");
    await expect(page.getByTestId("settings-workspace")).toBeVisible();
  });
});

test.describe("Phase 7 accessibility (axe, WCAG 2.2 AA)", () => {
  test("users and 3-view RBAC matrix have zero serious/critical issues", async ({ page }) => {
    await signInAs(page, "owner");

    await page.goto("/en/admin/users");
    await expect(page.getByRole("heading", { name: "Users" })).toBeVisible();
    await expectNoSeriousA11yIssues(page);

    await page.goto("/en/admin/roles");
    await expect(page.getByTestId("roles-table")).toBeVisible();
    await expectNoSeriousA11yIssues(page);

    await page.getByTestId("rbac-tab-matrix").click();
    await expect(page.getByTestId("rbac-cross-matrix")).toBeVisible();
    await expectNoSeriousA11yIssues(page);

    await page.getByTestId("rbac-tab-editor").click();
    await expect(page.getByTestId("rbac-inline-editor")).toBeVisible();
    await expectNoSeriousA11yIssues(page);
  });

  test("audit trail, settings and profile have zero serious/critical issues", async ({ page }) => {
    await signInAs(page, "owner");

    await page.goto("/en/audit-trail");
    await expect(page.getByTestId("audit-integrity")).toBeVisible();
    await expectNoSeriousA11yIssues(page);

    await page.goto("/en/settings/company");
    await expect(page.getByTestId("settings-workspace")).toBeVisible();
    await expectNoSeriousA11yIssues(page);

    await page.goto("/en/profile");
    await expect(page.getByTestId("profile-page")).toBeVisible();
    await expectNoSeriousA11yIssues(page);
  });
});

test.describe("Phase 7 responsive @responsive", () => {
  test("roles matrix, audit trail and settings do not overflow horizontally at 1280 px or 390 px", async ({ page }) => {
    await signInAs(page, "owner");

    for (const path of ["/en/admin/roles", "/en/audit-trail", "/en/settings/company", "/en/profile"]) {
      await page.goto(path);
      await expect(page.getByRole("main")).toBeVisible();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow, `horizontal overflow on ${path}`).toBeLessThanOrEqual(1);
    }
  });
});
