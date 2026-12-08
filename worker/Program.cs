using System;
using System.Globalization;
using System.IO;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Threading;
using Newtonsoft.Json;
using Npgsql;
using StackExchange.Redis;

namespace Worker
{
    public class Program
    {
        public static int Main(string[] args)
        {
            try
            {
                var passwordFile = Environment.GetEnvironmentVariable("POSTGRES_PASSWORD_FILE");
                var password = string.IsNullOrEmpty(passwordFile)
                    ? Environment.GetEnvironmentVariable("POSTGRES_PASSWORD")
                    : File.ReadAllText(passwordFile).TrimEnd('\n');
                if (string.IsNullOrEmpty(password))
                {
                    Console.Error.WriteLine("A PostgreSQL password is required");
                    return 1;
                }

                var settings = new NpgsqlConnectionStringBuilder
                {
                    Host = "db",
                    Username = "postgres",
                    Database = "postgres",
                    Password = password,
                    Timeout = 3,
                    CommandTimeout = 3
                };

                using var stopping = new CancellationTokenSource();
                using var termination = PosixSignalRegistration.Create(PosixSignal.SIGTERM, context =>
                {
                    context.Cancel = true;
                    stopping.Cancel();
                });
                using var interrupt = PosixSignalRegistration.Create(PosixSignal.SIGINT, context =>
                {
                    context.Cancel = true;
                    stopping.Cancel();
                });

                ProcessVotes(settings.ConnectionString, stopping.Token);
                return 0;
            }
            catch (PostgresException ex)
            {
                Console.Error.WriteLine($"Worker failed (PostgreSQL {ex.SqlState})");
                return 1;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"Worker failed ({ex.GetType().Name})");
                return 1;
            }
        }

        private static void ProcessVotes(string connectionString, CancellationToken stopping)
        {
            var redisOptions = ConfigurationOptions.Parse("redis");
            redisOptions.AbortOnConnectFail = false;
            using var redis = ConnectionMultiplexer.Connect(redisOptions);
            using var database = new NpgsqlConnection(connectionString);
            var queue = redis.GetDatabase();
            var consumer = Guid.NewGuid().ToString("N");
            RedisValue claimCursor = "0-0";
            StreamEntry? pending = null;
            var groupReady = false;

            while (!stopping.IsCancellationRequested)
            {
                try
                {
                    if (database.State != System.Data.ConnectionState.Open)
                    {
                        database.Open();
                        EnsureSchema(database);
                    }

                    if (!groupReady)
                    {
                        try
                        {
                            queue.StreamCreateConsumerGroup(VoteStream, Group, "0-0", createStream: true);
                        }
                        catch (RedisServerException ex) when (ex.Message.StartsWith("BUSYGROUP ", StringComparison.Ordinal))
                        {
                            // An earlier Worker already created the group.
                        }
                        groupReady = true;
                        claimCursor = "0-0";
                    }

                    if (!pending.HasValue)
                    {
                        var claimed = queue.StreamAutoClaim(VoteStream, Group, consumer, 10_000, claimCursor, count: 1);
                        claimCursor = claimed.NextStartId;
                        var entries = claimed.ClaimedEntries;
                        if (entries.Length == 0)
                        {
                            entries = queue.StreamReadGroup(VoteStream, Group, consumer, ">", count: 1);
                        }

                        if (entries.Length == 0)
                        {
                            stopping.WaitHandle.WaitOne(100);
                            continue;
                        }
                        pending = entries[0];
                    }

                    var entry = pending.Value;
                    if (ApplyVote(database, entry))
                    {
                        // Redis 8.2+ acknowledges and removes the entry atomically once all groups have acknowledged.
                        queue.Execute("XACKDEL", VoteStream, Group, "ACKED", "IDS", 1, entry.Id);
                    }
                    pending = null;
                }
                catch (Exception ex) when (ex is SocketException ||
                    ex is NpgsqlException postgres && (postgres.IsTransient || IsDatabaseRestarting(postgres)))
                {
                    database.Close();
                    Console.Error.WriteLine("Waiting for PostgreSQL");
                    stopping.WaitHandle.WaitOne(1000);
                }
                catch (Exception ex) when (ex is RedisConnectionException or RedisTimeoutException ||
                    ex is RedisServerException && ex.Message.StartsWith("NOGROUP ", StringComparison.Ordinal))
                {
                    groupReady = false;
                    Console.Error.WriteLine("Waiting for Redis");
                    stopping.WaitHandle.WaitOne(1000);
                }
            }
        }

        private const string VoteStream = "votes-stream";
        private const string Group = "vote-workers";

        private static void EnsureSchema(NpgsqlConnection connection)
        {
            using var transaction = connection.BeginTransaction();
            using var command = connection.CreateCommand();
            command.Transaction = transaction;
            command.CommandText = @"
                SELECT pg_advisory_xact_lock(5102);
                CREATE TABLE IF NOT EXISTS votes (
                    id VARCHAR(255) NOT NULL UNIQUE, vote VARCHAR(255) NOT NULL
                );
                ALTER TABLE votes ADD COLUMN IF NOT EXISTS event_ms NUMERIC(20, 0) NOT NULL DEFAULT 0,
                                  ADD COLUMN IF NOT EXISTS event_sequence NUMERIC(20, 0) NOT NULL DEFAULT 0";
            command.ExecuteNonQuery();
            transaction.Commit();
        }

        private static bool ApplyVote(NpgsqlConnection connection, StreamEntry entry)
        {
            var definition = new { vote = "", voter_id = "" };
            var payload = Array.Find(entry.Values, field => field.Name == "payload").Value;
            try
            {
                var vote = payload.IsNull ? null : JsonConvert.DeserializeAnonymousType((string)payload, definition);
                if (vote is not null && vote.vote is "a" or "b" &&
                    !string.IsNullOrEmpty(vote.voter_id) && vote.voter_id.Length <= 255 &&
                    !vote.voter_id.Contains('\0'))
                {
                    UpdateVote(connection, vote.voter_id, vote.vote, entry.Id.ToString());
                    return true;
                }
            }
            catch (JsonException)
            {
                // Keep malformed events pending for inspection without blocking newer votes.
            }
            Console.Error.WriteLine($"Invalid vote event {entry.Id}; left pending");
            return false;
        }

        private static bool IsDatabaseRestarting(NpgsqlException exception)
        {
            // Npgsql 4 does not mark server shutdown responses as transient.
            return exception is PostgresException postgres &&
                postgres.SqlState is "57P01" or "57P02" or "57P03";
        }

        private static void UpdateVote(NpgsqlConnection connection, string voterId, string vote, string eventId)
        {
            var id = eventId.Split('-');
            using var transaction = connection.BeginTransaction();
            using var command = connection.CreateCommand();
            command.Transaction = transaction;
            command.CommandText = @"
                INSERT INTO votes (id, vote, event_ms, event_sequence)
                VALUES (@id, @vote, @milliseconds, @sequence)
                ON CONFLICT (id) DO UPDATE
                SET vote = EXCLUDED.vote, event_ms = EXCLUDED.event_ms, event_sequence = EXCLUDED.event_sequence
                WHERE (votes.event_ms, votes.event_sequence) < (EXCLUDED.event_ms, EXCLUDED.event_sequence)";
            command.Parameters.AddWithValue("@id", voterId);
            command.Parameters.AddWithValue("@vote", vote);
            command.Parameters.AddWithValue("@milliseconds", (decimal)ulong.Parse(id[0], CultureInfo.InvariantCulture));
            command.Parameters.AddWithValue("@sequence", (decimal)ulong.Parse(id[1], CultureInfo.InvariantCulture));
            command.ExecuteNonQuery();
            transaction.Commit();
        }
    }
}
