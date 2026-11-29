using UnityEngine;

public class AudioManager : MonoBehaviour
{
    public static AudioManager Instance;

    [Header("Karakter Sesleri")]
    [Tooltip("Kısa tek adım sesleri. Boş bırakılırsa Resources/Footsteps klasöründekiler kullanılır.")]
    public AudioClip[] footstepSteps;
    [Range(0f, 1f)] public float walkStepVolume = 0.45f;
    [Range(0f, 1f)] public float runStepVolume = 0.75f;
    [Range(0f, 1f)] public float crouchStepVolume = 0.25f;

    // Eski uzun kayıtlar artık kullanılmıyor (sahnedeki atamalar bozulmasın diye alanlar duruyor)
    [HideInInspector] public AudioClip footstepWalk;
    [HideInInspector] public AudioClip footstepRun;

    private int lastStepIndex = -1;

    [Header("Kapı / Soru Sesleri")]
    public AudioClip doorOpen;
    public AudioClip correctAnswer;
    public AudioClip wrongAnswer;
    public AudioClip paperOpen;
    public AudioClip drawerOpen; // Çekmece açılma sesi eklendi

    private AudioSource sfxSource;
    private AudioSource footstepSource;

    void Awake()
    {
        if (Instance == null) Instance = this;
        else { Destroy(gameObject); return; }

        sfxSource = gameObject.AddComponent<AudioSource>();
        sfxSource.playOnAwake = false;

        footstepSource = gameObject.AddComponent<AudioSource>();
        footstepSource.playOnAwake = false;
        footstepSource.loop = false;

        if (footstepSteps == null || footstepSteps.Length == 0)
        {
            footstepSteps = Resources.LoadAll<AudioClip>("Footsteps");
        }
        if (footstepSteps.Length == 0)
        {
            Debug.LogWarning("[AudioManager] Adım sesi bulunamadı (Assets/Resources/Footsteps).");
        }
    }

    // Oyun durduğunda (soru veya ipucu açıkken) çalan ayak sesini anında susturur
    void Update()
    {
        if (Time.timeScale == 0)
        {
            StopFootstep();
        }
    }

    // Normal kısa sesler için
    public void Play(AudioClip clip, float volume = 1f)
    {
        if (clip == null || sfxSource == null) return;
        sfxSource.PlayOneShot(clip, volume);
    }

    // KAPI SESİ GÜNCELLEMESİ: Sesin üst üste binip uzamasını engeller
    public void PlayDoorOpen()
    {
        if (doorOpen == null || sfxSource == null) return;
        sfxSource.Stop();
        sfxSource.clip = doorOpen; 
        sfxSource.Play();
    }

    // Tek bir adım sesi çalar. Aynı sesi art arda çalmaz ve perdeyi biraz değiştirir ki adımlar tekdüze durmasın.
    public void PlayFootstep(bool isRunning, bool isCrouching = false)
    {
        // Panel açıkken veya oyun duraklatıldığında adım sesi çalınmaz
        if (Time.timeScale == 0 || footstepSource == null || footstepSteps == null || footstepSteps.Length == 0) return;

        int index = Random.Range(0, footstepSteps.Length);
        if (footstepSteps.Length > 1 && index == lastStepIndex) index = (index + 1) % footstepSteps.Length;
        lastStepIndex = index;

        float volume = isCrouching ? crouchStepVolume : (isRunning ? runStepVolume : walkStepVolume);
        footstepSource.pitch = Random.Range(0.93f, 1.07f) * (isRunning ? 1.05f : 1f);
        footstepSource.PlayOneShot(footstepSteps[index], volume);
    }

    public void StopFootstep()
    {
        if (footstepSource != null && footstepSource.isPlaying)
            footstepSource.Stop();
    }

    public void PlayCorrect()    => Play(correctAnswer, 1f);
    public void PlayWrong()      => Play(wrongAnswer,   1f);
    public void PlayPaperOpen()  => Play(paperOpen,     1f);
    public void PlayDrawerOpen() => Play(drawerOpen,    1f); // Çekmece sesi tetikleyicisi
}