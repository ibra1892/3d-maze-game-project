using System.Collections.Generic;
using System.IO;
using System.Linq;
using UnityEditor;
using UnityEngine;

// Tools > Kullanılmayan Varlıkları Temizle
//
// Finds the files in an asset pack folder (by default the RPG Dungeon Pack) that the game never uses
// and moves them to the recycle bin. "Used" means: reachable from the scenes in Build Settings
// (and from Resources folders), following every reference (prefab -> material -> texture ...).
// Nothing is removed until you press the delete button, and the list is shown first.
public class UnusedAssetCleaner : EditorWindow
{
    private const string DefaultFolder = "Assets/RPG Dungeon Pack Sample";

    private string folder = DefaultFolder;
    private bool keepAssetsUsedOutsideFolder = false;

    private readonly List<Item> unused = new List<Item>();
    private readonly List<Item> used = new List<Item>();
    private List<string> ignoredScenes = new List<string>();
    private bool scanned;
    private bool showUsed;
    private Vector2 scroll;

    private class Item
    {
        public string Path;
        public long Bytes;
        public bool Selected = true;
    }

    [MenuItem("Tools/Kullanılmayan Varlıkları Temizle")]
    public static void Open()
    {
        GetWindow<UnusedAssetCleaner>("Varlık Temizleyici").minSize = new Vector2(560, 420);
    }

    private void OnGUI()
    {
        EditorGUILayout.LabelField("Paket klasöründe oyunda kullanılmayan dosyaları bulur.", EditorStyles.wordWrappedLabel);
        EditorGUILayout.Space();

        folder = EditorGUILayout.TextField("Klasör", folder);
        keepAssetsUsedOutsideFolder = EditorGUILayout.ToggleLeft(
            "Klasör dışındaki prefab/materyallerin kullandıklarını da koru (daha temkinli, daha az siler)",
            keepAssetsUsedOutsideFolder);

        if (GUILayout.Button("Tara", GUILayout.Height(28))) Scan();

        if (!scanned) return;

        EditorGUILayout.Space();
        EditorGUILayout.HelpBox(
            $"Kullanılan: {used.Count} dosya ({FormatSize(used.Sum(i => i.Bytes))})\n" +
            $"Kullanılmayan: {unused.Count} dosya ({FormatSize(unused.Sum(i => i.Bytes))})",
            MessageType.Info);

        if (ignoredScenes.Count > 0)
        {
            EditorGUILayout.HelpBox(
                "Build Settings'te olmayan bu sahneler hesaba katılmadı (içlerindeki objeler pembe görünebilir):\n" +
                string.Join("\n", ignoredScenes),
                MessageType.Warning);
        }

        scroll = EditorGUILayout.BeginScrollView(scroll);
        foreach (Item item in unused)
        {
            EditorGUILayout.BeginHorizontal();
            item.Selected = EditorGUILayout.ToggleLeft(item.Path.Substring(folder.Length).TrimStart('/'), item.Selected);
            GUILayout.Label(FormatSize(item.Bytes), GUILayout.Width(80));
            EditorGUILayout.EndHorizontal();
        }

        showUsed = EditorGUILayout.Foldout(showUsed, "Kullanıldığı için kalacak dosyalar");
        if (showUsed)
        {
            foreach (Item item in used)
            {
                EditorGUILayout.LabelField(item.Path.Substring(folder.Length).TrimStart('/'), FormatSize(item.Bytes));
            }
        }
        EditorGUILayout.EndScrollView();

        List<Item> selected = unused.Where(i => i.Selected).ToList();
        EditorGUI.BeginDisabledGroup(selected.Count == 0);
        if (GUILayout.Button($"Seçilen {selected.Count} dosyayı geri dönüşüm kutusuna taşı ({FormatSize(selected.Sum(i => i.Bytes))})", GUILayout.Height(32)))
        {
            DeleteSelected(selected);
        }
        EditorGUI.EndDisabledGroup();
    }

    private void Scan()
    {
        folder = folder.Trim().TrimEnd('/');
        if (!AssetDatabase.IsValidFolder(folder))
        {
            EditorUtility.DisplayDialog("Klasör bulunamadı", folder + " diye bir klasör yok.", "Tamam");
            return;
        }

        // 1. Roots: the scenes the game is built from, plus everything in Resources folders
        var roots = new List<string>();
        var buildScenes = EditorBuildSettings.scenes.Where(s => s.enabled).Select(s => s.path).ToList();
        roots.AddRange(buildScenes);

        foreach (string guid in AssetDatabase.FindAssets("", new[] { "Assets" }))
        {
            string path = AssetDatabase.GUIDToAssetPath(guid);
            if (AssetDatabase.IsValidFolder(path)) continue;
            bool inResources = path.Contains("/Resources/");
            bool outsideFolder = !IsInside(path, folder);
            bool isScene = path.EndsWith(".unity");

            if (inResources) roots.Add(path);
            else if (keepAssetsUsedOutsideFolder && outsideFolder && !isScene) roots.Add(path);
        }

        // 2. Everything those roots reference, directly or indirectly
        var dependencies = new HashSet<string>(AssetDatabase.GetDependencies(roots.Distinct().ToArray(), true));

        // 3. Split the folder's files into used / unused
        used.Clear();
        unused.Clear();
        foreach (string guid in AssetDatabase.FindAssets("", new[] { folder }))
        {
            string path = AssetDatabase.GUIDToAssetPath(guid);
            if (AssetDatabase.IsValidFolder(path)) continue;
            var item = new Item { Path = path, Bytes = FileSize(path) };
            (dependencies.Contains(path) ? used : unused).Add(item);
        }
        used.Sort((a, b) => b.Bytes.CompareTo(a.Bytes));
        unused.Sort((a, b) => b.Bytes.CompareTo(a.Bytes));

        ignoredScenes = AssetDatabase.FindAssets("t:Scene", new[] { "Assets" })
            .Select(AssetDatabase.GUIDToAssetPath)
            .Where(p => !buildScenes.Contains(p) && !IsInside(p, folder))
            .ToList();

        if (buildScenes.Count == 0)
        {
            EditorUtility.DisplayDialog("Uyarı",
                "Build Settings'te hiç sahne yok, bu yüzden her şey kullanılmıyor görünür. Önce sahneleri ekleyin.", "Tamam");
        }

        scanned = true;
    }

    private void DeleteSelected(List<Item> selected)
    {
        bool ok = EditorUtility.DisplayDialog(
            "Dosyalar silinsin mi?",
            $"{selected.Count} dosya ({FormatSize(selected.Sum(i => i.Bytes))}) geri dönüşüm kutusuna taşınacak.\n\n" +
            "Sonra sahneleri açıp her şeyin yerinde olduğunu kontrol edin. Bir sorun olursa GitHub Desktop'ta " +
            "değişiklikleri geri alabilirsiniz (commit etmeden önce).",
            "Sil", "Vazgeç");
        if (!ok) return;

        var failed = new List<string>();
        AssetDatabase.MoveAssetsToTrash(selected.Select(i => i.Path).ToArray(), failed);
        RemoveEmptyFolders(folder);
        AssetDatabase.Refresh();

        if (failed.Count > 0)
        {
            Debug.LogWarning("[Temizleyici] Silinemeyen dosyalar:\n" + string.Join("\n", failed));
        }
        Debug.Log($"[Temizleyici] {selected.Count - failed.Count} dosya silindi.");

        if (AssetDatabase.IsValidFolder(folder)) Scan();
        else scanned = false;
    }

    private static void RemoveEmptyFolders(string root)
    {
        if (!AssetDatabase.IsValidFolder(root)) return;
        foreach (string sub in AssetDatabase.GetSubFolders(root)) RemoveEmptyFolders(sub);
        if (AssetDatabase.FindAssets("", new[] { root }).Length == 0) AssetDatabase.DeleteAsset(root);
    }

    private static bool IsInside(string path, string folderPath)
    {
        return path == folderPath || path.StartsWith(folderPath + "/");
    }

    private static long FileSize(string assetPath)
    {
        string full = Path.Combine(Directory.GetCurrentDirectory(), assetPath);
        return File.Exists(full) ? new FileInfo(full).Length : 0;
    }

    private static string FormatSize(long bytes)
    {
        if (bytes >= 1024L * 1024 * 1024) return (bytes / (1024f * 1024 * 1024)).ToString("0.00") + " GB";
        if (bytes >= 1024L * 1024) return (bytes / (1024f * 1024)).ToString("0.0") + " MB";
        return (bytes / 1024f).ToString("0") + " KB";
    }
}
