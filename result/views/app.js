const socket = io.connect();
const backgroundA = document.getElementById('background-stats-1');
const backgroundB = document.getElementById('background-stats-2');
const scoreA = document.getElementById('score-a');
const scoreB = document.getElementById('score-b');
const voteCount = document.getElementById('result');
const formatPercent = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1
});

socket.on('message', function () {
  document.body.style.opacity = 1;
});

socket.on('scores', function (json) {
  const { a = 0, b = 0 } = JSON.parse(json);
  const total = a + b;
  const percentA = total > 0 ? Math.round(a / total * 100) : 50;
  const percentB = 100 - percentA;

  backgroundA.style.width = percentA + '%';
  backgroundB.style.width = percentB + '%';
  scoreA.textContent = formatPercent.format(percentA) + '%';
  scoreB.textContent = formatPercent.format(percentB) + '%';
  voteCount.textContent = total === 0 ? 'No votes yet' : total + (total === 1 ? ' vote' : ' votes');
});
