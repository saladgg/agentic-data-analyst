import { getConfig } from "@/server/config";

// A bad setup stops the server instead of failing each request.
try {
  getConfig();
} catch (error) {
  console.error(`Refusing to start: ${(error as Error).message}`);
  process.exit(1);
}
