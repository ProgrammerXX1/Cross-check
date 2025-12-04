// cpp/plagio_core.cpp
#include <vector>
#include <string>
#include <unordered_set>
#include <cstdint>
#include <cstring>
#include <cctype>
#include <algorithm>

extern "C" {

// Структура результата, совместимая с ctypes.Structure
struct PlagioScoreResult {
    double score;      // jaccard
    double j;          // jaccard
    double c;          // c_ab
    double c_ab;       // inter / |A|
    double c_ba;       // inter / |B|
    int32_t inter;     // |A ∩ B|
    int32_t q_shingles;
    int32_t d_shingles;
};

// Простейшая нормализация под шинглы:
// - lower
// - \r\n -> ' '
// - всё, что не буква/цифра/подчёркивание, превращаем в пробел
static std::string normalize_for_shingles_cpp(const char* s) {
    std::string out;
    out.reserve(std::strlen(s));
    auto is_word_char = [](unsigned char ch) -> bool {
        if (ch == '_') return true;
        if (std::isalnum(ch)) return true;
        return false;
    };

    bool prev_space = false;
    for (const char* p = s; *p; ++p) {
        unsigned char ch = static_cast<unsigned char>(*p);
        if (ch == '\r' || ch == '\n' || ch == '\t') {
            if (!prev_space) {
                out.push_back(' ');
                prev_space = true;
            }
            continue;
        }
        ch = static_cast<unsigned char>(std::tolower(ch));
        if (is_word_char(ch)) {
            out.push_back(static_cast<char>(ch));
            prev_space = false;
        } else {
            if (!prev_space) {
                out.push_back(' ');
                prev_space = true;
            }
        }
    }
    // trim справа
    while (!out.empty() && out.back() == ' ') {
        out.pop_back();
    }
    return out;
}

static std::vector<std::string> simple_tokens(const std::string& text) {
    std::vector<std::string> tokens;
    tokens.reserve(1024);
    std::string cur;
    for (char ch : text) {
        if (ch == ' ') {
            if (!cur.empty()) {
                tokens.emplace_back(std::move(cur));
                cur.clear();
            }
        } else {
            cur.push_back(ch);
        }
    }
    if (!cur.empty()) {
    tokens.emplace_back(std::move(cur));
    }
    return tokens;
}

static std::unordered_set<std::uint64_t> word_shingles(
    const std::vector<std::string>& tokens,
    int k
) {
    std::unordered_set<std::uint64_t> res;
    if ((int)tokens.size() < k) return res;

    for (int i = 0; i <= (int)tokens.size() - k; ++i) {
        std::string sh;
        for (int j = 0; j < k; ++j) {
            if (j > 0) sh.push_back(' ');
            sh += tokens[i + j];
        }
        // простой std::hash, на практике можно заменить на что-то стабильное
        std::uint64_t h = std::hash<std::string>{}(sh);
        res.insert(h);
    }
    return res;
}

static void jc_from_sets(
    const std::unordered_set<std::uint64_t>& a,
    const std::unordered_set<std::uint64_t>& b,
    int32_t& inter,
    int32_t& qn,
    int32_t& dn,
    double& j,
    double& c_ab
) {
    qn = static_cast<int32_t>(a.size());
    dn = static_cast<int32_t>(b.size());
    if (qn == 0 || dn == 0) {
        inter = 0;
        j = 0.0;
        c_ab = 0.0;
        return;
    }
    int32_t count = 0;
    if (a.size() <= b.size()) {
        for (auto& h : a) {
            if (b.find(h) != b.end()) {
                ++count;
            }
        }
    } else {
        for (auto& h : b) {
            if (a.find(h) != a.end()) {
                ++count;
            }
        }
    }
    inter = count;
    if (inter == 0) {
        j = 0.0;
        c_ab = 0.0;
        return;
    }
    int64_t union_sz = (int64_t)qn + (int64_t)dn - (int64_t)inter;
    if (union_sz <= 0) union_sz = 1;
    j = (double)inter / (double)union_sz;
    c_ab = (double)inter / (double)qn;
}

// Основная функция: text_a vs text_b, k=9, без spans
// Возвращает 0 при успехе.
int score_pair_k9(
    const char* text_a,
    const char* text_b,
    PlagioScoreResult* out
) {
    if (!text_a || !text_b || !out) return -1;

    std::string norm_a = normalize_for_shingles_cpp(text_a);
    std::string norm_b = normalize_for_shingles_cpp(text_b);

    auto toks_a = simple_tokens(norm_a);
    auto toks_b = simple_tokens(norm_b);

    auto sh_a = word_shingles(toks_a, 9);
    auto sh_b = word_shingles(toks_b, 9);

    int32_t inter = 0, qn = 0, dn = 0;
    double j = 0.0, c_ab = 0.0;
    jc_from_sets(sh_a, sh_b, inter, qn, dn, j, c_ab);
    double c_ba = (dn > 0) ? ((double)inter / (double)dn) : 0.0;

    out->score       = j;
    out->j           = j;
    out->c           = c_ab;
    out->c_ab        = c_ab;
    out->c_ba        = c_ba;
    out->inter       = inter;
    out->q_shingles  = qn;
    out->d_shingles  = dn;
    return 0;
}

} // extern "C"
