// Shows how long a waiting form has been waiting. Optional: every page works without it.
(function () {
  function start(form) {
    var target = document.querySelector(form.getAttribute("data-waiting"));
    if (!target) return;
    var begin = Date.now();
    target.textContent = "已经等了 0 秒";
    window.setInterval(function () {
      target.textContent = "已经等了 " + Math.floor((Date.now() - begin) / 1000) + " 秒";
    }, 1000);
  }

  document.querySelectorAll("form[data-waiting]").forEach(function (form) {
    form.addEventListener("submit", function () {
      start(form);
    });
  });
})();
