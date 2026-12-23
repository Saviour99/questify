/* Dashboard charts, drawn with Chart.js from the figures in #chart-data. */
(() => {
  const source = document.getElementById("chart-data");
  if (!source || !window.Chart) return;  // the tables on the page still show the figures
  const data = JSON.parse(source.textContent);
  const css = getComputedStyle(document.documentElement);
  const token = (name) => css.getPropertyValue(name).trim();
  const ink = token("--ink"), soft = token("--ink-soft"), rule = token("--rule"), pen = token("--pen");

  Chart.defaults.font.family = token("--sans");
  Chart.defaults.color = soft;
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) Chart.defaults.animation = false;

  const tooltip = { backgroundColor: ink, padding: 10, cornerRadius: 8, displayColors: false };
  const count = { beginAtZero: true, ticks: { precision: 0 }, grid: { color: rule }, border: { display: false } };
  const category = { grid: { display: false }, border: { color: rule }, ticks: { autoSkipPadding: 12, maxRotation: 0 } };

  const bars = (entry, horizontal) => ({
    type: "bar",
    data: {
      labels: entry.labels,
      datasets: [{ label: entry.label, data: entry.values, backgroundColor: pen, hoverBackgroundColor: ink,
                   borderRadius: 4, maxBarThickness: horizontal ? 16 : 28 }],
    },
    options: {
      maintainAspectRatio: false,
      indexAxis: horizontal ? "y" : "x",
      interaction: { mode: "index", intersect: false, axis: horizontal ? "y" : "x" },
      plugins: { legend: { display: false }, tooltip },
      scales: horizontal ? { x: count, y: category } : { x: category, y: count },
    },
  });

  const doughnut = (entry) => ({
    type: "doughnut",
    data: {
      labels: entry.labels,
      datasets: [{ data: entry.values, backgroundColor: entry.colours, borderColor: token("--sheet"), borderWidth: 2 }],
    },
    options: { maintainAspectRatio: false, cutout: "68%", plugins: { legend: { display: false }, tooltip } },
  });

  document.fonts.ready.then(() => {
    document.querySelectorAll("canvas[data-chart]").forEach((canvas) => {
      const entry = data[canvas.dataset.chart];
      const kind = canvas.dataset.kind;
      new Chart(canvas, kind === "doughnut" ? doughnut(entry) : bars(entry, kind === "bars"));
    });
  });
})();
