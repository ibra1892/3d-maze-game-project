using System.Collections.Generic;
using UnityEngine;

public class WallMapPlaque : MonoBehaviour
{
    [Header("Screen Reference (Boş bırakırsan MapScreen'i kendi bulur)")]
    public Renderer screenRenderer;

    [Header("Amber LED Colors")]
    public Color backgroundColor = new Color(0.01f, 0.008f, 0.006f, 1f);
    public Color wallFillColor = new Color(0.14f, 0.08f, 0.03f, 1f);
    public Color wallEdgeColor = new Color(1.0f, 0.62f, 0.12f, 1f);   // Parlayan kehribar
    public Color playerHereColor = new Color(1.0f, 0.18f, 0.12f, 1f); // Kırmızı "Buradasın"
    public Color doorMarkerColor = new Color(0.45f, 0.90f, 1.0f, 1f); // Kapı işareti
    public Color exitMarkerColor = new Color(0.35f, 1.0f, 0.45f, 1f); // Yeşil çıkış işareti

    [Header("Marker Thickness")]
    [Range(2, 8)]
    public int doorBarThickness = 4;

    private Texture2D generatedTexture;
    private Color[] pixels;
    private int texSize;
    private const int CellPixels = 18;

    private bool isInitialized;
    private int[,] cachedGrid;
    private int cachedWidth;
    private int cachedLength;
    private Vector2Int cachedCenterCell;
    private Vector2Int cachedViewCenter;
    private Vector2Int cachedForwardDir;
    private Vector2Int cachedRightDir;
    private int cachedRadius;
    private Vector2Int cachedExitCell;
    private bool cachedShowDoors;
    private HashSet<Vector2Int> localDoorCells;

    private void OnEnable()
    {
        DoorController.OnDoorOpened += HandleDoorOpened;
    }

    private void OnDisable()
    {
        DoorController.OnDoorOpened -= HandleDoorOpened;
    }

    public void BuildLocalMap(
        int[,] mazeGrid,
        int width,
        int length,
        Vector2Int centerCell,
        Vector2Int forwardDir,
        int radius,
        HashSet<Vector2Int> doorCells,
        Vector2Int exitCell,
        bool showDoors)
    {
        if (screenRenderer == null)
        {
            Transform screen = transform.Find("MapScreen");
            if (screen != null) screenRenderer = screen.GetComponent<Renderer>();
        }

        if (screenRenderer == null) return;

        cachedGrid = mazeGrid;
        cachedWidth = width;
        cachedLength = length;
        cachedCenterCell = centerCell;
        cachedForwardDir = forwardDir;
        cachedRightDir = new Vector2Int(forwardDir.y, -forwardDir.x);
        cachedRadius = radius;
        cachedExitCell = exitCell;
        cachedShowDoors = showDoors;

        int gridSpan = radius * 2 + 1;
        texSize = gridSpan * CellPixels;

        int viewCenterX = (width >= gridSpan)
            ? Mathf.Clamp(centerCell.x, radius, width - 1 - radius)
            : width / 2;
        int viewCenterZ = (length >= gridSpan)
            ? Mathf.Clamp(centerCell.y, radius, length - 1 - radius)
            : length / 2;
        cachedViewCenter = new Vector2Int(viewCenterX, viewCenterZ);

        // Sadece bu haritanın gördüğü alandaki kapıları kendi listemize al
        localDoorCells = new HashSet<Vector2Int>();
        if (doorCells != null)
        {
            foreach (Vector2Int doorCell in doorCells)
            {
                if (Mathf.Abs(doorCell.x - cachedViewCenter.x) <= radius &&
                    Mathf.Abs(doorCell.y - cachedViewCenter.y) <= radius)
                {
                    localDoorCells.Add(doorCell);
                }
            }
        }

        if (generatedTexture != null) Destroy(generatedTexture);
        generatedTexture = new Texture2D(texSize, texSize, TextureFormat.RGBA32, false);
        generatedTexture.filterMode = FilterMode.Point;
        generatedTexture.wrapMode = TextureWrapMode.Clamp;
        pixels = new Color[texSize * texSize];

        isInitialized = true;
        RedrawMap();

        Material matInstance = screenRenderer.material;
        matInstance.SetColor("_BaseColor", Color.white);
        matInstance.SetTexture("_BaseMap", generatedTexture);
        matInstance.SetTexture("_EmissionMap", generatedTexture);
        matInstance.SetColor("_EmissionColor", Color.white * 2.2f);
        matInstance.EnableKeyword("_EMISSION");
    }

    private void HandleDoorOpened(Vector2Int openedCell)
    {
        if (!isInitialized || !cachedShowDoors || localDoorCells == null) return;

        if (localDoorCells.Remove(openedCell))
        {
            RedrawMap();
        }
    }

    private void RedrawMap()
    {
        for (int i = 0; i < pixels.Length; i++) pixels[i] = backgroundColor;

        for (int localY = -cachedRadius; localY <= cachedRadius; localY++)
        {
            for (int localX = -cachedRadius; localX <= cachedRadius; localX++)
            {
                Vector2Int worldCell = cachedViewCenter + cachedRightDir * localX + cachedForwardDir * localY;
                int pxStart = (localX + cachedRadius) * CellPixels;
                int pyStart = (localY + cachedRadius) * CellPixels;

                bool isWall = IsWall(cachedGrid, cachedWidth, cachedLength, worldCell.x, worldCell.y);

                if (isWall)
                {
                    FillRect(pixels, texSize, pxStart, pyStart, CellPixels, CellPixels, wallFillColor);

                    int edgeThickness = 3;
                    if (!IsWall(cachedGrid, cachedWidth, cachedLength, worldCell.x + cachedForwardDir.x, worldCell.y + cachedForwardDir.y))
                        FillRect(pixels, texSize, pxStart, pyStart + CellPixels - edgeThickness, CellPixels, edgeThickness, wallEdgeColor);

                    if (!IsWall(cachedGrid, cachedWidth, cachedLength, worldCell.x - cachedForwardDir.x, worldCell.y - cachedForwardDir.y))
                        FillRect(pixels, texSize, pxStart, pyStart, CellPixels, edgeThickness, wallEdgeColor);

                    if (!IsWall(cachedGrid, cachedWidth, cachedLength, worldCell.x + cachedRightDir.x, worldCell.y + cachedRightDir.y))
                        FillRect(pixels, texSize, pxStart + CellPixels - edgeThickness, pyStart, edgeThickness, CellPixels, wallEdgeColor);

                    if (!IsWall(cachedGrid, cachedWidth, cachedLength, worldCell.x - cachedRightDir.x, worldCell.y - cachedRightDir.y))
                        FillRect(pixels, texSize, pxStart, pyStart, edgeThickness, CellPixels, wallEdgeColor);
                }
                else
                {
                    if (worldCell == cachedExitCell)
                    {
                        DrawDoorBar(pixels, texSize, worldCell, pxStart, pyStart, doorBarThickness + 1, exitMarkerColor);
                    }
                    else if (cachedShowDoors && localDoorCells != null && localDoorCells.Contains(worldCell))
                    {
                        DrawDoorBar(pixels, texSize, worldCell, pxStart, pyStart, doorBarThickness, doorMarkerColor);
                    }
                }
            }
        }

        Vector2Int playerOffset = cachedCenterCell - cachedViewCenter;
        int playerLocalX = playerOffset.x * cachedRightDir.x + playerOffset.y * cachedRightDir.y;
        int playerLocalY = playerOffset.x * cachedForwardDir.x + playerOffset.y * cachedForwardDir.y;

        int playerPx = (playerLocalX + cachedRadius) * CellPixels + CellPixels / 2;
        int playerPy = (playerLocalY + cachedRadius) * CellPixels + CellPixels / 2;
        DrawCircle(pixels, texSize, playerPx, playerPy, 4, playerHereColor);

        generatedTexture.SetPixels(pixels);
        generatedTexture.Apply();
    }

    private void DrawDoorBar(Color[] buffer, int size, Vector2Int worldCell, int pxStart, int pyStart, int thickness, Color color)
    {
        bool wallLocalLeft = IsWall(cachedGrid, cachedWidth, cachedLength, worldCell.x - cachedRightDir.x, worldCell.y - cachedRightDir.y);
        bool wallLocalRight = IsWall(cachedGrid, cachedWidth, cachedLength, worldCell.x + cachedRightDir.x, worldCell.y + cachedRightDir.y);
        bool wallLocalUp = IsWall(cachedGrid, cachedWidth, cachedLength, worldCell.x + cachedForwardDir.x, worldCell.y + cachedForwardDir.y);
        bool wallLocalDown = IsWall(cachedGrid, cachedWidth, cachedLength, worldCell.x - cachedForwardDir.x, worldCell.y - cachedForwardDir.y);

        int offset = (CellPixels - thickness) / 2;

        if (wallLocalLeft && wallLocalRight)
        {
            // Koridor haritada dikey -> Kapı soldaki duvardan sağdaki duvara ince çizgi
            FillRect(buffer, size, pxStart, pyStart + offset, CellPixels, thickness, color);
        }
        else if (wallLocalUp && wallLocalDown)
        {
            // Koridor haritada yatay -> Kapı alttaki duvardan üstteki duvara ince çizgi
            FillRect(buffer, size, pxStart + offset, pyStart, thickness, CellPixels, color);
        }
        else
        {
            FillRect(buffer, size, pxStart + 5, pyStart + 5, CellPixels - 10, CellPixels - 10, color);
        }
    }

    private bool IsWall(int[,] grid, int width, int length, int x, int z)
    {
        if (x < 0 || x >= width || z < 0 || z >= length) return true;
        return grid[x, z] == 1;
    }

    private void FillRect(Color[] buffer, int size, int x, int y, int w, int h, Color color)
    {
        for (int dy = 0; dy < h; dy++)
        {
            int py = y + dy;
            if (py < 0 || py >= size) continue;
            for (int dx = 0; dx < w; dx++)
            {
                int px = x + dx;
                if (px < 0 || px >= size) continue;
                buffer[py * size + px] = color;
            }
        }
    }

    private void DrawCircle(Color[] buffer, int size, int cx, int cy, int r, Color color)
    {
        int r2 = r * r;
        for (int dy = -r; dy <= r; dy++)
        {
            for (int dx = -r; dx <= r; dx++)
            {
                if (dx * dx + dy * dy <= r2)
                {
                    int px = cx + dx;
                    int py = cy + dy;
                    if (px >= 0 && px < size && py >= 0 && py < size)
                        buffer[py * size + px] = color;
                }
            }
        }
    }

    private void OnDestroy()
    {
        if (generatedTexture != null) Destroy(generatedTexture);
    }
}