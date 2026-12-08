(() => {
  const currency = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB" });
  const colors = ["#13644b", "#d88a34", "#4378ac", "#985b83", "#759637", "#597070", "#d46866"];

  function drawChart(canvasId, dataId, type) {
    const canvas = document.getElementById(canvasId);
    if (!canvas || typeof Chart === "undefined") return;
    const rows = JSON.parse(document.getElementById(dataId).textContent);
    const isBar = type === "bar";
    if (isBar) {
      canvas.parentElement.style.height = Math.max(12, rows.length * 2.45 + 3) + "rem";
    }

    new Chart(canvas, {
      type,
      data: {
        labels: rows.map((row) => row.label),
        datasets: [{
          data: rows.map((row) => Number(row.amount)),
          backgroundColor: isBar
            ? rows.map((row) => Number(row.amount) < 0 ? "#4378ac" : "#13644b")
            : rows.map((_, index) => colors[index % colors.length]),
          borderWidth: isBar ? 0 : 2,
          borderRadius: isBar ? 5 : 0,
          borderColor: "#ffffff",
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        indexAxis: isBar ? "y" : "x",
        animation: false,
        onClick: (_event, elements) => {
          const row = rows[elements[0]?.index];
          if (row?.url) window.location.assign(row.url);
        },
        onHover: (_event, elements) => {
          canvas.style.cursor = elements.length ? "pointer" : "default";
        },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: (context) => currency.format(context.raw) } },
        },
        scales: isBar ? {
          x: {
            grid: { color: "#e5ebe6" },
            ticks: { maxTicksLimit: 4 },
          },
          y: { grid: { display: false }, ticks: { autoSkip: false } },
        } : undefined,
      },
    });
  }

  drawChart("expenses-chart", "report-expenses", "bar");
  drawChart("incomes-chart", "report-incomes", "doughnut");
})();
