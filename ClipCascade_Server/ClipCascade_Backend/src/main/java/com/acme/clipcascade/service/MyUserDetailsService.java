package com.acme.clipcascade.service;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.security.core.userdetails.UserDetails;
import org.springframework.security.core.userdetails.UserDetailsPasswordService;
import org.springframework.security.core.userdetails.UserDetailsService;
import org.springframework.security.core.userdetails.UsernameNotFoundException;
import org.springframework.stereotype.Service;

import com.acme.clipcascade.model.UserPrincipal;
import com.acme.clipcascade.model.Users;
import com.acme.clipcascade.repo.UserRepo;

@Service
public class MyUserDetailsService implements UserDetailsService, UserDetailsPasswordService {

    private static final Logger logger = LoggerFactory.getLogger(MyUserDetailsService.class);

    private final UserRepo userRepo;
    private final BruteForceProtectionService bruteForceProtectionService;

    MyUserDetailsService(
            UserRepo userRepo,
            BruteForceProtectionService bruteForceProtectionService) {

        this.userRepo = userRepo;
        this.bruteForceProtectionService = bruteForceProtectionService;
    }

    @Override
    public UserDetails loadUserByUsername(String username) throws UsernameNotFoundException {
        return userRepo.findById(username)
                .map(user -> new UserPrincipal(
                        user,
                        bruteForceProtectionService))
                .orElseThrow(() -> new UsernameNotFoundException("User not found: " + username));
    }

    /**
     * Stores the encoded format 2 credential of an account that has just
     * proven its format 1 password (docs/LOGIN_FORMAT_2.md).
     */
    @Override
    public UserDetails updatePassword(UserDetails user, String newPassword) {
        return userRepo.findById(user.getUsername())
                .map(stored -> {
                    stored.setPassword(newPassword);
                    Users saved = userRepo.save(stored);
                    logger.info("Moved account {} to sign-in format 2", saved.getUsername());
                    return (UserDetails) new UserPrincipal(saved, bruteForceProtectionService);
                })
                .orElseThrow(() -> new UsernameNotFoundException("User not found: " + user.getUsername()));
    }

}
