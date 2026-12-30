// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { renderMarkdownInline, renderMarkdownMessage } from "./markdown";

function shown(message: string, typed = false): HTMLElement {
  const node = document.createElement("div");
  node.innerHTML = renderMarkdownMessage(message, { typed });
  return node;
}

describe("renderMarkdownInline", () => {
  it("keeps a placeholder as it is written and loads nothing", () => {
    const node = document.createElement("div");
    node.innerHTML = renderMarkdownInline("Send `id=1` with <your-token> ![x](https://example.test/x.png)");
    expect(node.textContent).toBe("Send id=1 with <your-token> x");
    expect(node.querySelector("img")).toBeNull();
  });

  it("shows a line it cannot format whole, as plain text", () => {
    const line = `${"*".repeat(5_000)}<b>a</b>${"*".repeat(5_000)}`;
    const node = document.createElement("div");
    node.innerHTML = renderMarkdownInline(line);
    expect(node.textContent).toBe(line);
  });
});

describe("renderMarkdownMessage", () => {
  it("formats the message and opens its links in another tab", () => {
    const node = shown("**Not needed.** See [the notes](https://example.test/notes)\n\n- one\n- two");
    expect(node.querySelector("strong")?.textContent).toBe("Not needed.");
    expect(node.querySelectorAll("li")).toHaveLength(2);
    const link = node.querySelector("a");
    expect([link?.getAttribute("href"), link?.target, link?.rel]).toEqual(["https://example.test/notes", "_blank", "noopener noreferrer"]);
  });

  it.each([
    "<img src=x onerror=alert(1)>",
    "before <b onclick=alert(1)>bold</b> after",
    "<script>alert(1)</script>",
  ])("shows %s as the text it is", (message) => {
    const node = shown(message);
    expect(node.textContent?.trim()).toBe(message);
    expect(node.querySelector("img, b, script")).toBeNull();
  });

  it.each(["![chart](https://example.test/chart.png)", "![chart][one]\n\n[one]: https://example.test/chart.png"])(
    "shows %s as a link to the image, which is not requested", (message) => {
      const node = shown(message);
      expect(node.querySelector("img")).toBeNull();
      expect(node.textContent?.trim()).toBe("chart");
      expect(node.querySelector("a")?.getAttribute("href")).toBe("https://example.test/chart.png");
    });

  it("opens the address and shows the title that were written", () => {
    const [bare, titled] = shown('<https://example.test/?a=1&b=2> [notes](https://example.test/ "A & B")').querySelectorAll("a");
    expect(bare.href).toBe("https://example.test/?a=1&b=2");
    expect(titled.title).toBe("A & B");
  });

  it("keeps the backslashes a person typed, and lets the agent escape with them", () => {
    const pattern = String.raw`Match \d+\.\d+ in C:\_work`;
    expect(shown(pattern, true).textContent?.trim()).toBe(pattern);
    const command = shown("curl -X POST \\\n  -d @body", true);
    expect(command.textContent?.trim()).toMatch(/^curl -X POST \\\s*-d @body$/);
    expect(command.querySelectorAll("br")).toHaveLength(1);
    expect(shown(String.raw`\*not bold\*`).textContent?.trim()).toBe("*not bold*");
  });

  it.each([">".repeat(15_000), `${"*".repeat(5_000)}a${"*".repeat(5_000)}`, `${"*a ".repeat(100_000)}\n<img src=x>`])(
    "shows a message it cannot format whole, as plain text", (message) => {
      for (const typed of [false, true]) {
        const node = shown(message, typed);
        expect(node.textContent).toBe(message.replace("\n", ""));
        expect(node.querySelector("img")).toBeNull();
      }
    });

  it("gives a link that would run a script no address", () => {
    expect(shown("[open](javascript:alert(1))").querySelector("a")?.hasAttribute("href")).toBe(false);
  });
});
