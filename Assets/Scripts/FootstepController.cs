using UnityEngine;

// PlayerMovement ile aynı objeye ekle.
// Her adımda kısa bir adım sesi çalar (uzun bir kaydı baştan başlatmak yerine), böylece:
//  - yürümeye başlar başlamaz ilk adım hemen duyulur,
//  - sağ/sol gibi yön değiştirince ses kesilip baştan başlamaz,
//  - koşma sesi sadece karakter gerçekten koşarken çalar (stamina bitince yürüme sesine döner).
public class FootstepController : MonoBehaviour
{
    [Header("Adım Aralığı (sn)")]
    public float walkStepInterval   = 0.5f;
    public float runStepInterval    = 0.32f;
    public float crouchStepInterval = 0.7f;

    [Tooltip("Hareket bu kadar saniye kesilmezse durmuş sayılmaz (yön değiştirirken ses kesilmesin)")]
    public float stopGraceTime = 0.15f;

    private PlayerMovement player;
    private float stepTimer;
    private float notMovingTime;

    void Start()
    {
        player = GetComponent<PlayerMovement>();
    }

    void Update()
    {
        if (player == null || AudioManager.Instance == null) return;

        bool grounded = player.controller != null && player.controller.isGrounded;
        bool walking = player.IsMoving && grounded && Time.timeScale > 0f;

        if (!walking)
        {
            // Kısa kesintileri (yön değiştirme, küçük bir takılma) yok say
            notMovingTime += Time.deltaTime;
            if (notMovingTime >= stopGraceTime) stepTimer = 0f; // durdu: bir sonraki adım hemen çalsın
            return;
        }

        notMovingTime = 0f;
        float interval = player.IsCrouchingNow ? crouchStepInterval
                       : player.IsRunning ? runStepInterval
                       : walkStepInterval;

        // Yürümeden koşmaya geçince bir sonraki adımı uzun süre bekletme
        if (stepTimer > interval) stepTimer = interval;

        stepTimer -= Time.deltaTime;
        if (stepTimer <= 0f)
        {
            AudioManager.Instance.PlayFootstep(player.IsRunning, player.IsCrouchingNow);
            stepTimer += interval;
            if (stepTimer < 0f) stepTimer = interval;
        }
    }
}
