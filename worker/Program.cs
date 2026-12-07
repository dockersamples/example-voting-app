using System;
using System.IO;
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
            var definition = new { vote = "", voter_id = "" };
            var pending = RedisValue.Null;

            while (!stopping.IsCancellationRequested || !pending.IsNull)
            {
                try
                {
                    if (database.State != System.Data.ConnectionState.Open)
                    {
                        database.Open();
                        using var schema = database.CreateCommand();
                        schema.CommandText = @"CREATE TABLE IF NOT EXISTS votes (
                                                   id VARCHAR(255) NOT NULL UNIQUE,
                                                   vote VARCHAR(255) NOT NULL
                                               )";
                        schema.ExecuteNonQuery();
                    }

                    if (pending.IsNull && !stopping.IsCancellationRequested)
                    {
                        pending = redis.GetDatabase().ListLeftPop("votes");
                    }

                    if (!pending.IsNull)
                    {
                        var vote = JsonConvert.DeserializeAnonymousType((string)pending, definition);
                        UpdateVote(database, vote.voter_id, vote.vote);
                        pending = RedisValue.Null;
                        Console.WriteLine($"Processed vote for '{vote.vote}' by '{vote.voter_id}'");
                    }
                    else
                    {
                        stopping.WaitHandle.WaitOne(100);
                    }
                }
                catch (NpgsqlException ex) when (ex.IsTransient || IsDatabaseRestarting(ex))
                {
                    database.Close();
                    Console.Error.WriteLine("Waiting for PostgreSQL");
                    WaitToRetry(stopping, pending);
                }
                catch (RedisConnectionException)
                {
                    Console.Error.WriteLine("Waiting for Redis");
                    WaitToRetry(stopping, pending);
                }
                catch (RedisTimeoutException)
                {
                    Console.Error.WriteLine("Waiting for Redis");
                    WaitToRetry(stopping, pending);
                }
            }
        }

        private static bool IsDatabaseRestarting(NpgsqlException exception)
        {
            // Npgsql 4 does not mark server shutdown responses as transient.
            return exception is PostgresException postgres &&
                postgres.SqlState is "57P01" or "57P02" or "57P03";
        }

        private static void WaitToRetry(CancellationToken stopping, RedisValue pending)
        {
            if (pending.IsNull)
            {
                stopping.WaitHandle.WaitOne(1000);
            }
            else
            {
                // Finish the already-dequeued vote during the shutdown grace period.
                Thread.Sleep(1000);
            }
        }

        private static void UpdateVote(NpgsqlConnection connection, string voterId, string vote)
        {
            using var command = connection.CreateCommand();
            command.CommandText = "INSERT INTO votes (id, vote) VALUES (@id, @vote)";
            command.Parameters.AddWithValue("@id", voterId);
            command.Parameters.AddWithValue("@vote", vote);
            try
            {
                command.ExecuteNonQuery();
            }
            catch (PostgresException ex) when (ex.SqlState == PostgresErrorCodes.UniqueViolation)
            {
                command.CommandText = "UPDATE votes SET vote = @vote WHERE id = @id";
                command.ExecuteNonQuery();
            }
        }
    }
}
