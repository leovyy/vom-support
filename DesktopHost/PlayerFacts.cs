using System.Reflection;
using System.Runtime.Loader;
using System.Security.Cryptography;
using System.Text.Json;

internal static class PlayerFacts
{
    internal static int ReadClasses(string directory, string expectedDigest)
    {
        try
        {
            var folder = Path.GetFullPath(directory);
            var path = Path.Combine(folder, "Client.Main.dll");
            using (var stream = File.OpenRead(path))
                if (!Convert.ToHexString(SHA256.HashData(stream)).Equals(expectedDigest, StringComparison.OrdinalIgnoreCase))
                    return 2;

            // 独立诊断进程只读取签名玩家程序集中的角色创建类，不启动游戏或访问账号。
            var context = new AssemblyLoadContext("PlayerFacts");
            context.Resolving += (loader, name) =>
            {
                var dependency = Path.Combine(folder, name.Name + ".dll");
                return File.Exists(dependency) ? loader.LoadFromAssemblyPath(dependency) : null;
            };
            var game = context.LoadFromAssemblyPath(path);
            var type = game.GetType("Client.Main.Controls.UI.SelectCharacter.CharacterCreationDialog", throwOnError: true)!;
            if (type.GetField("Classes", BindingFlags.Public | BindingFlags.Static)?.GetValue(null) is not Array classes || classes.Length is < 1 or > 32)
                return 2;
            Console.WriteLine(JsonSerializer.Serialize(classes.Cast<object>().Select(value => value.ToString()).ToArray()));
            return 0;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ReflectionTypeLoadException or
            TypeLoadException or TypeInitializationException or BadImageFormatException or ArgumentException)
        { return 2; }
    }
}
