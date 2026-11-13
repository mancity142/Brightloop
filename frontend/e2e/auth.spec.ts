import { expect, test } from "@playwright/test";

import { runId } from "./helpers";

test("register a customer account and land in the portal", async ({ page }) => {
  const email = `e2e-reg-${runId()}@example.com`;

  await page.goto("/register");
  await page.getByLabel("Full name").fill("E2E Registered");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Register" }).click();

  await expect(page).toHaveURL(/\/app\/subscriptions$/);
  await expect(
    page.getByText("You have no subscriptions yet"),
  ).toBeVisible();
});

test("login rejects a wrong password, then succeeds", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill("seed-cust-000000@example.com");
  await page.getByLabel("Password").fill("WrongPass1!");
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.locator(".error-text")).toBeVisible();

  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/app\/subscriptions$/);
  await expect(page.getByText("(customer)")).toBeVisible();
});

test("logout returns to the login page", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill("seed-cust-000000@example.com");
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.getByText("(customer)")).toBeVisible();

  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page).toHaveURL(/\/login$/);
});
