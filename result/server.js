var express = require('express'),
    fs = require('fs'),
    { Pool } = require('pg'),
    cookieParser = require('cookie-parser'),
    app = express(),
    path = require('path'),
    server = require('http').Server(app),
    io = require('socket.io')(server);

var port = process.env.PORT || 4000;

io.on('connection', function (socket) {

  socket.emit('message', { text : 'Welcome!' });

  socket.on('subscribe', function (data) {
    socket.join(data.channel);
  });
});

var passwordFile = process.env.POSTGRES_PASSWORD_FILE;
var pool = new Pool({
  host: 'db',
  user: 'postgres',
  database: 'postgres',
  password: passwordFile
    ? fs.readFileSync(passwordFile, 'utf8').replace(/\n+$/, '')
    : process.env.POSTGRES_PASSWORD,
  connectionTimeoutMillis: 2000,
  statement_timeout: 2000
});

var ready = false;
var lastError;
var pollTimer;
var stopping = false;

pool.on('error', function () {
  ready = false;
});

async function getVotes() {
  try {
    var result = await pool.query('SELECT vote, COUNT(id) AS count FROM votes GROUP BY vote');
    ready = true;
    lastError = undefined;
    io.sockets.emit('scores', JSON.stringify(collectVotesFromResult(result)));
  } catch (err) {
    ready = false;
    var code = err.code || err.name;
    if (lastError !== code) {
      console.error(code === '42P01' ? 'Waiting for votes schema' : 'Waiting for database (' + code + ')');
      lastError = code;
    }
  } finally {
    if (!stopping) {
      pollTimer = setTimeout(getVotes, 1000);
    }
  }
}

app.get('/healthz', function (req, res) {
  res.sendStatus(ready ? 200 : 503);
});

function collectVotesFromResult(result) {
  var votes = {a: 0, b: 0};

  result.rows.forEach(function (row) {
    votes[row.vote] = parseInt(row.count);
  });

  return votes;
}

app.use(cookieParser());
app.use(express.urlencoded({ extended: false }));
app.use(express.static(__dirname + '/views'));

app.get('/', function (req, res) {
  res.sendFile(path.resolve(__dirname + '/views/index.html'));
});

server.listen(port, function () {
  var port = server.address().port;
  console.log('App running on port ' + port);
  getVotes();
});

function shutdown() {
  if (stopping) return;
  stopping = true;
  clearTimeout(pollTimer);
  io.close(function () {
    // Engine.IO can retain timers for clients that stopped polling.
    pool.end().then(() => process.exit(0), () => process.exit(1));
  });
  server.closeAllConnections();
}

process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);
