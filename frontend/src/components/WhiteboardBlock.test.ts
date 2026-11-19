import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import WhiteboardBlock from "@/components/WhiteboardBlock.vue";

vi.mock("@/api/whiteboards", () => ({ markWhiteboardUsed: vi.fn(async () => ({})) }));

function board(id: string, title: string, lastUsed: string) {
  return { id, tutor_id: "t-1", student_id: "s-1", group_id: null, url: `https://miro.com/${id}`, title, last_used_at: lastUsed };
}

describe("WhiteboardBlock", () => {
  it("одна доска - сама плитка на всю ячейку, без рамки-контейнера", async () => {
    const wrapper = mount(WhiteboardBlock, { props: { boards: [board("1", "Алгебра", "2026-11-01")], canManage: true } });

    const tile = wrapper.find("[data-board-single] a");
    expect(tile.attributes("href")).toBe("https://miro.com/1");
    expect(tile.text()).toContain("Алгебра");
    expect(wrapper.find("[data-boards-lg]").exists()).toBe(false);

    await wrapper.find('button[aria-label="Изменить доски"]').trigger("click");
    expect(wrapper.emitted("manage")).toHaveLength(1);
  });

  it("несколько досок - контейнер «Доска» со всеми кнопками", () => {
    const wrapper = mount(WhiteboardBlock, {
      props: { boards: [board("1", "Алгебра", "2026-11-01"), board("2", "Геометрия", "2026-11-05")] },
    });

    expect(wrapper.find("[data-board-single]").exists()).toBe(false);
    const links = wrapper.findAll("[data-boards-lg] a");
    // Последняя открытая - первой.
    expect(links.map((a) => a.text())).toEqual(["Геометрия", "Алгебра"]);
  });

  it("без досок - подсказка или кнопка добавления", () => {
    expect(mount(WhiteboardBlock, { props: { boards: [], emptyText: "Нет досок" } }).text()).toContain("Нет досок");
    expect(mount(WhiteboardBlock, { props: { boards: [], canManage: true } }).text()).toContain("Добавить доску");
  });
});
