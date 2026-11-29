// Static data survives scene changes, so the menu scene can hand the login and the
// chosen room over to the game scene, and the game scene can hand the result back.
public static class GameSession
{
    // Set by the main menu. If empty (game scene started directly), QuestionManager uses its own value.
    public static string ServerUrl = "";

    // Login token of the student (empty when nobody is logged in).
    public static string Token = "";

    // "First Last" of the logged-in student.
    public static string PlayerName = "";

    // Nickname shown on leaderboards instead of the real name (empty until the student picks one).
    public static string Nickname = "";

    // Room the student chose in the menu.
    public static string RoomCode = "";

    // Filled by the menu when the student enters a room (POST /api/rooms/<code>/start):
    // the room and its questions as JSON, so the game scene does not have to load them again,
    // and the entry (attempt) the result will be saved under.
    public static string PreloadedRoomJson = "";
    public static int AttemptId;
    public static int MaxAttempts;      // 0 = unlimited
    public static int AttemptsLeft = -1; // -1 = unlimited

    // Result of the game that just ended. The main menu shows it on the end-of-game (lobby) screen,
    // then clears it. Null when there is nothing to show.
    public static GameResult LastResult;

    // A message for the main menu, e.g. when the game scene could not load the room.
    public static string MenuNotice = "";

    public static bool IsLoggedIn
    {
        get { return !string.IsNullOrEmpty(Token); }
    }

    public class GameResult
    {
        public string RoomCode;
        public bool Won;
        public float Score;
        public int SolvedQuestionCount;
        public int TotalQuestionCount;
        public int DurationSeconds;
        public int FailedAttempts;
        public int HintsUsed;
        public int MaxAttempts;   // 0 = unlimited
        public int AttemptsLeft;  // -1 = unlimited
        public bool Saved;  // true once the server accepted the result
    }
}
