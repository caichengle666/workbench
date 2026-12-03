/* 群聊管家选择器：保留原生 select 作为数据源，但用页面控件绘制展开菜单，避免操作系统接管选项面板。 */
(function () {
  var picker = document.getElementById("gleadPicker");
  var select = document.getElementById("glead");
  var trigger = document.getElementById("gleadTrigger");
  var valueLabel = document.getElementById("gleadValue");
  var menu = document.getElementById("gleadMenu");
  if (!picker || !select || !trigger || !valueLabel || !menu) return;

  function enabledOptions() {
    return Array.prototype.slice.call(menu.querySelectorAll(".glead-option:not(:disabled)"));
  }

  function close(restoreFocus) {
    menu.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
    if (restoreFocus) trigger.focus();
  }

  function sync() {
    var selected = select.options[select.selectedIndex];
    valueLabel.textContent = selected ? selected.textContent : "";
    menu.textContent = "";
    Array.prototype.forEach.call(select.options, function (option) {
      var item = document.createElement("button");
      item.type = "button";
      item.className = "glead-option";
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", option.selected ? "true" : "false");
      item.setAttribute("tabindex", "-1");
      item.disabled = option.disabled;
      item.dataset.value = option.value;
      item.textContent = option.textContent;
      item.addEventListener("click", function () {
        select.value = item.dataset.value;
        select.dispatchEvent(new Event("change", { bubbles: true }));
        sync();
        close(true);
      });
      menu.appendChild(item);
    });
  }

  function open() {
    sync();
    menu.hidden = false;
    trigger.setAttribute("aria-expanded", "true");
    var options = enabledOptions();
    var active = options.find(function (item) { return item.getAttribute("aria-selected") === "true"; }) || options[0];
    if (active) active.focus();
  }

  function move(delta, toEnd) {
    var options = enabledOptions();
    if (!options.length) return;
    var index = options.indexOf(document.activeElement);
    if (toEnd === "first") index = 0;
    else if (toEnd === "last") index = options.length - 1;
    else index = (index + delta + options.length) % options.length;
    options[index].focus();
  }

  trigger.addEventListener("click", function () {
    if (menu.hidden) open();
    else close(false);
  });
  trigger.addEventListener("keydown", function (event) {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    if (menu.hidden) open();
    if (event.key === "ArrowUp") move(0, "last");
  });
  menu.addEventListener("keydown", function (event) {
    if (event.key === "ArrowDown") { event.preventDefault(); move(1); }
    else if (event.key === "ArrowUp") { event.preventDefault(); move(-1); }
    else if (event.key === "Home") { event.preventDefault(); move(0, "first"); }
    else if (event.key === "End") { event.preventDefault(); move(0, "last"); }
    else if (event.key === "Enter" || event.key === " ") {
      var active = document.activeElement;
      if (active && active.classList.contains("glead-option")) {
        event.preventDefault();
        active.click();
      }
    } else if (event.key === "Escape") {
      event.preventDefault();
      close(true);
    } else if (event.key === "Tab") {
      close(true);
    }
  });
  select.addEventListener("change", sync);
  document.addEventListener("pointerdown", function (event) {
    if (!picker.contains(event.target)) close(false);
  });

  window.ChatCaretakerPicker = { sync: sync, close: close };
  sync();
})();
