(function () {
  "use strict";

  const palette = ["#245b7a", "#ffbf47", "#4a9d78", "#8a6bbd", "#bd5a60", "#6b7b8c"];

  function cssSize(canvas) {
    const width = Math.max(canvas.clientWidth || 640, 320);
    const height = Math.max(canvas.clientHeight || 260, 220);
    return { width, height, ratio: window.devicePixelRatio || 1 };
  }

  function prepare(canvas) {
    const size = cssSize(canvas);
    canvas.width = Math.round(size.width * size.ratio);
    canvas.height = Math.round(size.height * size.ratio);
    canvas.style.width = `${size.width}px`;
    canvas.style.height = `${size.height}px`;
    const context = canvas.getContext("2d");
    context.setTransform(size.ratio, 0, 0, size.ratio, 0, 0);
    context.clearRect(0, 0, size.width, size.height);
    return { context, width: size.width, height: size.height };
  }

  function drawText(context, text, x, y, options = {}) {
    context.fillStyle = options.color || "#6b7b8c";
    context.font = options.font || "12px Inter, Segoe UI, sans-serif";
    context.textAlign = options.align || "left";
    context.textBaseline = options.baseline || "middle";
    context.fillText(String(text), x, y);
  }

  function drawGrid(context, plot, maxValue) {
    context.strokeStyle = "#e8eef3";
    context.lineWidth = 1;
    context.fillStyle = "#6b7b8c";
    for (let index = 0; index <= 4; index += 1) {
      const value = maxValue * (1 - index / 4);
      const y = plot.top + (plot.height * index) / 4;
      context.beginPath();
      context.moveTo(plot.left, y + 0.5);
      context.lineTo(plot.left + plot.width, y + 0.5);
      context.stroke();
      drawText(context, Math.round(value), plot.left - 10, y, { align: "right" });
    }
  }

  function labels(context, values, plot) {
    const step = Math.max(1, Math.ceil(values.length / 6));
    values.forEach((value, index) => {
      if (index % step && index !== values.length - 1) return;
      const x = values.length === 1 ? plot.left + plot.width / 2 : plot.left + (plot.width * index) / (values.length - 1);
      drawText(context, value, x, plot.top + plot.height + 22, { align: "center" });
    });
  }

  function drawCartesian(canvas, type, labelsData, valuesData, seriesLabel, colors) {
    const { context, width, height } = prepare(canvas);
    const plot = { left: 46, top: 22, width: width - 68, height: height - 66 };
    const values = valuesData.map((value) => Number(value) || 0);
    const max = Math.max(1, ...values);
    drawGrid(context, plot, max);
    labels(context, labelsData, plot);

    if (type === "bar") {
      const slot = plot.width / Math.max(values.length, 1);
      const barWidth = Math.max(8, Math.min(44, slot * 0.62));
      values.forEach((value, index) => {
        const x = plot.left + slot * index + (slot - barWidth) / 2;
        const barHeight = (value / max) * plot.height;
        const y = plot.top + plot.height - barHeight;
        context.fillStyle = Array.isArray(colors) ? colors[index % colors.length] : "#245b7a";
        context.beginPath();
        context.roundRect(x, y, barWidth, barHeight, 6);
        context.fill();
      });
    } else {
      const points = values.map((value, index) => ({
        x: values.length === 1 ? plot.left + plot.width / 2 : plot.left + (plot.width * index) / (values.length - 1),
        y: plot.top + plot.height - (value / max) * plot.height,
      }));
      context.beginPath();
      points.forEach((point, index) => (index ? context.lineTo(point.x, point.y) : context.moveTo(point.x, point.y)));
      context.lineTo(points[points.length - 1]?.x || plot.left, plot.top + plot.height);
      context.lineTo(points[0]?.x || plot.left, plot.top + plot.height);
      context.closePath();
      context.fillStyle = "rgba(36, 91, 122, .11)";
      context.fill();
      context.beginPath();
      points.forEach((point, index) => (index ? context.lineTo(point.x, point.y) : context.moveTo(point.x, point.y)));
      context.strokeStyle = "#245b7a";
      context.lineWidth = 3;
      context.lineJoin = "round";
      context.stroke();
      points.forEach((point) => {
        context.fillStyle = "#ffffff";
        context.beginPath();
        context.arc(point.x, point.y, 4, 0, Math.PI * 2);
        context.fill();
        context.strokeStyle = "#245b7a";
        context.lineWidth = 2;
        context.stroke();
      });
    }

    drawText(context, seriesLabel || "", plot.left, 8, { color: "#10283f", font: "700 12px Inter, Segoe UI, sans-serif", baseline: "top" });
  }

  function drawDonut(canvas, labelsData, valuesData, colors) {
    const { context, width, height } = prepare(canvas);
    const values = valuesData.map((value) => Number(value) || 0);
    const total = Math.max(values.reduce((sum, value) => sum + value, 0), 1);
    const radius = Math.min(height, width * 0.48) * 0.29;
    const centerX = width * 0.32;
    const centerY = height * 0.48;
    let start = -Math.PI / 2;
    values.forEach((value, index) => {
      const end = start + (value / total) * Math.PI * 2;
      context.beginPath();
      context.moveTo(centerX, centerY);
      context.arc(centerX, centerY, radius, start, end);
      context.closePath();
      context.fillStyle = Array.isArray(colors) ? colors[index % colors.length] : palette[index % palette.length];
      context.fill();
      start = end;
    });
    context.beginPath();
    context.arc(centerX, centerY, radius * 0.58, 0, Math.PI * 2);
    context.fillStyle = "#ffffff";
    context.fill();
    drawText(context, total, centerX, centerY, { color: "#10283f", font: "750 20px Inter, Segoe UI, sans-serif", align: "center" });
    labelsData.forEach((label, index) => {
      const y = 42 + index * 24;
      context.fillStyle = Array.isArray(colors) ? colors[index % colors.length] : palette[index % palette.length];
      context.fillRect(width * 0.58, y - 6, 10, 10);
      drawText(context, `${label}  ${values[index] || 0}`, width * 0.58 + 18, y, { color: "#364b60" });
    });
  }

  function draw(canvas, type, labelsData, valuesData, seriesLabel, colors) {
    if (!canvas) return;
    if (type === "doughnut") drawDonut(canvas, labelsData, valuesData, colors);
    else drawCartesian(canvas, type, labelsData, valuesData, seriesLabel, colors);
  }

  window.LibraryCharts = { draw };
})();
